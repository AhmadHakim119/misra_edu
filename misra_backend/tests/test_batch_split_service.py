import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from pypdf import PdfReader, PdfWriter
from services.batch_split_service import propose_ranges,validate_ranges,split_ranges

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
        from unittest.mock import patch
        from services.batch_split_service import analyze_pdf
        pages=[SimpleNamespace(extract_text=lambda text=text:text) for text in ['Student ID: 123 Page 1 of 2','Page 2 of 2','Student ID: 456 Page 1 of 1']]
        with patch('services.batch_split_service.PdfReader',return_value=SimpleNamespace(pages=pages)),patch('services.inference_service.generate_setup') as ai:
            result=analyze_pdf('synthetic.pdf')
        self.assertEqual(result['page_ranges'],[[1,2],[3,3]])
        ai.assert_not_called()
