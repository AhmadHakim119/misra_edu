import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from pypdf import PdfReader, PdfWriter
from services.batch_split_service import analyze_with_template,propose_ranges,validate_ranges,split_ranges

class BatchSplitTests(unittest.TestCase):
    def test_identity_changes_create_variable_length_papers(self):
        result=propose_ranges([{'student_id':'123'},{},{'student_id':'456'},{},{},{'student_id':'789'}])
        self.assertEqual(result['page_ranges'],[[1,2],[3,5],[6,6]])
        self.assertIn('confirm',result['message'])
    def test_repeated_identity_does_not_split_continuation(self):
        result=propose_ranges([{'student_id':'123'},{'student_id':'123'},{'student_id':'456'}])
        self.assertEqual(result['page_ranges'],[[1,2],[3,3]])
    def test_missing_boundaries_require_manual_input(self):
        with self.assertRaisesRegex(ValueError,'No reliable'):propose_ranges([{},{}])
    def test_first_page_markers_propose_boundary(self):
        self.assertEqual(propose_ranges([{'first_page':True},{},{'first_page':True}])['page_ranges'],[[1,2],[3,3]])
    def test_ranges_reject_gaps_overlaps_missing_pages_and_booleans(self):
        for value in [[[1,2],[2,4]],[[1,2],[4,4]],[[1,3]],[[True,4]],[[1,5]]]:
            with self.subTest(value=value),self.assertRaises(ValueError):validate_ranges(value,4)
    def test_split_preserves_page_count_and_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'combined.pdf';writer=PdfWriter()
            for width in [100,200,300,400]:writer.add_blank_page(width=width,height=500)
            with path.open('wb') as output:writer.write(output)
            paths=split_ranges(SimpleNamespace(path=path),[[1,1],[2,4]])
            self.assertEqual([len(PdfReader(p).pages) for p in paths],[1,3])
            self.assertEqual([float(p.mediabox.width) for p in PdfReader(paths[1]).pages],[200,300,400])
            self.assertTrue(path.exists())

    def test_readable_student_headers_and_page_numbers_need_no_ai_call(self):
        from services.batch_split_service import analyze_pdf
        pages=[SimpleNamespace(extract_text=lambda text=text:text) for text in ['Student ID: 123 Page 1 of 2','Page 2 of 2','Student ID: 456 Page 1 of 1']]
        with patch('services.batch_split_service.PdfReader',return_value=SimpleNamespace(pages=pages)),patch('services.inference_service.generate_ocr') as ai:
            result=analyze_pdf('synthetic.pdf')
        self.assertEqual(result['page_ranges'],[[1,2],[3,3]])
        ai.assert_not_called()

    def test_template_preview_keeps_unmatched_and_repeated_pages_for_review(self):
        from PIL import Image
        from schemas.exam_template import AlignmentSettings
        from services.template_alignment_service import PageMatch

        numbers = (1, 2, None, 1, 2, 2, 3, 1, 3, 2, 1, 3, None, None, 1, 2, 3)
        matches = [[PageMatch(object(), 40, 60) if number == candidate else PageMatch(None)
                    for candidate in (1, 2, 3)] for number in numbers]
        matches[12] = [PageMatch(None), PageMatch(object(), 42, 60), PageMatch(object(), 40, 60)]
        template = SimpleNamespace(pages=[None] * 3, settings=AlignmentSettings())
        images = [Image.new('RGB', (8, 8)) for _ in numbers]
        images[2].paste('white', (0, 0, 8, 8))
        with (patch('pdf2image.convert_from_path', side_effect=(images[:12], images[12:])),
              patch('services.template_alignment_service.render_pages', return_value=[None] * 3),
              patch('services.template_alignment_service.pair_matches', side_effect=(matches[:12], matches[12:])),
              patch('services.inference_service.generate_ocr', side_effect=AssertionError('Unexpected provider call'))):
            result = analyze_with_template('synthetic.pdf', len(numbers), template, b'blank')
        self.assertEqual(result['template_pages'], list(numbers))
        self.assertEqual(result['page_ranges'], [[1, 3], [4, 7], [8, 10], [11, 14], [15, 17]])
        checks = result['page_checks']
        self.assertEqual([check['scan_page'] for check in checks], list(range(1, len(numbers) + 1)))
        self.assertEqual([checks[index]['status'] for index in (0, 2, 12, 13)],
                         ['matched', 'blank_like', 'ambiguous', 'unmatched'])
        self.assertAlmostEqual(checks[0]['alignment_score'], 40 / 60)
        self.assertEqual(result['range_checks'][0]['missing_template_pages'], [3])
        self.assertEqual(result['range_checks'][0]['unmatched_scan_pages'], [3])
        self.assertEqual(result['range_checks'][1]['repeated_template_pages'], [2])
        self.assertTrue(result['range_checks'][2]['out_of_order'])
        self.assertEqual(result['range_checks'][4]['status'], 'matched')
        summary = '\n'.join(result['reasons'])
        for text in ('unmatched scan pages 3', 'repeated template pages 2', 'pages appear out of order', 'missing template pages 2'):
            self.assertIn(text, summary)
