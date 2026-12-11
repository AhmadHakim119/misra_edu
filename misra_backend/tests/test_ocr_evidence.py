import json
import io
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pydantic import ValidationError
from PIL import Image, ImageDraw
import numpy as np

os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")

from database import Base
import models  # noqa: F401
from models import Answer, AnswerSource, Question, Submission
from services.ocr_service import (
    OCRPageResult, OCRSegment, _is_cover_mark, _question_for_segment,
    _normalize_question_number, _visual_mapping_second_pass,
    assert_reprocessing_allowed, extract_page, extract_template_page, process_submission,
)
from services.whole_paper_mapping_service import reconcile_paper
from services.extraction_review_service import build_extraction_review


class OcrEvidenceTests(unittest.TestCase):
    def test_template_ocr_retries_capped_crop_without_printed_ruling(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
        from services.inference_service import LocalInferenceCapacityError
        from services.template_alignment_service import AlignedPage

        blank = np.full((40, 50, 3), 255, dtype=np.uint8)
        blank[12, 10:40] = 0
        scan = blank.copy()
        scan[14:18, 20] = 0
        page = AlignedPage(0, 0, scan, np.eye(3), scan.shape[:2], [
            {'question_number': '3', 'pixels': [10, 10, 40, 30]},
        ], blank)

        def read(**request):
            prompt, image = request['contents']
            if 'diagram labels' not in prompt:
                raise LocalInferenceCapacityError('Test limit')
            pixels = np.asarray(image)
            self.assertTrue(np.all(pixels[2] == 255))
            self.assertTrue(np.all(pixels[4:8, 10] == 0))
            return 'state 1'

        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate', side_effect=read):
            result = extract_template_page(page, [{'number': '3'}])
        segment, = result.segments
        self.assertEqual((segment.text, segment.legibility), ('state 1', 'partial'))
        self.assertEqual(segment.bounding_box, result.answer_regions[0].bounding_box)
        self.assertTrue(result.coverage_reported_complete)

    def test_verified_marked_choice_requires_ink_at_model_selection(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
        from services.template_alignment_service import AlignedPage

        scan = np.full((100, 100, 3), 255, dtype=np.uint8)
        page = AlignedPage(0, 0, scan, np.eye(3), scan.shape[:2], [{
            'question_number': '1', 'pixels': [80, 10, 90, 75], 'blank': True,
            'choice_rows': [{'number': 1, 'ink': [1, 0, 35, 2], 'pixels': [10, 10, 30, 40]},
                            {'number': 2, 'ink': [0, 20, 15, 0], 'pixels': [10, 50, 30, 80]}],
        }])
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                return_value='A') as read:
            result = extract_template_page(page, [{'number': '1'}])
        self.assertEqual([segment.text for segment in result.segments], ['1. C'])
        self.assertEqual([region.segment_indices for region in result.answer_regions], [[0], []])
        self.assertFalse(result.coverage_reported_complete)
        self.assertAlmostEqual(result.segments[0].bounding_box.x, .1)
        read.assert_called_once()

    def test_local_template_reads_each_box_independently(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
        from services.template_alignment_service import AlignedPage

        page = AlignedPage(0, 0, np.full((100, 100, 3), 255, dtype=np.uint8), np.eye(3), (100, 100), [
            {'question_number': '1', 'pixels': [10, 10, 90, 25]},
            {'question_number': '2', 'pixels': [10, 50, 90, 70]},
        ])
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                side_effect=['B', 'First line\nSecond line']) as read:
            result = extract_template_page(page, [{'number': '1'}, {'number': '2'}])
        self.assertEqual([len(call.kwargs['contents']) for call in read.call_args_list], [2, 2])
        self.assertEqual([(item.question_number, item.text) for item in result.segments],
                         [('1', 'B'), ('2', 'First line\nSecond line')])

    def test_template_number_recovery_keeps_original_box_and_requests_review(self):
        from services.template_alignment_service import AlignedPage
        from services.inference_profiles import FULL_LOCAL_PROFILE, LOCAL_PROFILE, local_profile, profile_scope
        scan = np.full((100, 200, 3), 255, dtype=np.uint8)
        blank = scan.copy()
        bounds = [0, 0, scan.shape[1], scan.shape[0]]
        aligned = AlignedPage(0, 0, scan, np.eye(3), scan.shape[:2], [{'question_number': '2', 'pixels': bounds}], blank)
        context = [{'number': '2', 'question': 'Find the signed value.'}]
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate', return_value='N'), \
                patch('services.printed_quantity_ocr.recover_printed_quantity', return_value='−٤ N') as recover:
            local = extract_template_page(aligned, context)
        self.assertEqual(recover.call_args.args[0], 'N')
        np.testing.assert_array_equal(recover.call_args.args[1], scan)
        np.testing.assert_array_equal(recover.call_args.args[2], blank)
        segment, = local.segments
        self.assertEqual((segment.text, segment.legibility), ('−٤ N', 'partial'))
        self.assertEqual(segment.bounding_box, local.answer_regions[0].bounding_box)
        self.assertIn('Check the sign and digits', local.answer_regions[0].note)
        gemini_response = json.dumps({'2': {'text': 'N', 'language': 'en', 'legibility': 'clear', 'has_math': False}})
        with profile_scope(local_profile(LOCAL_PROFILE)), patch('services.ocr_service.generate', return_value=gemini_response), \
                patch('services.printed_quantity_ocr.recover_printed_quantity') as recover:
            hosted = extract_template_page(aligned, context)
        recover.assert_not_called()
        self.assertEqual(hosted.segments[0].text, 'N')

    def test_template_reader_sends_only_answer_crops_and_keeps_failed_box(self):
        from services.template_alignment_service import AlignedPage
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope

        page = np.full((100, 100, 3), 255, dtype=np.uint8)
        page[:20] = 0  # Original printed question outside the approved boxes.
        aligned = AlignedPage(0, 0, page, np.eye(3), (100, 100), [
            {'question_number': '1', 'pixels': [10, 30, 90, 45]},
            {'question_number': '2', 'pixels': [10, 60, 90, 80]},
        ])
        sizes = []

        def read(**request):
            sizes.extend((image.size, image.getextrema()[0]) for image in request['contents'][1:])
            self.assertEqual(request['response_schema']['required'], ['1', '2'])
            return json.dumps({'1': {'text': '−٤ N', 'language': 'mixed', 'legibility': 'clear', 'has_math': False},
                               '2': {'text': '', 'language': 'en', 'legibility': 'illegible', 'has_math': False}})

        with patch('services.ocr_service.generate', side_effect=read):
            result = extract_template_page(aligned, [{'number': '1', 'question': 'Find force'},
                                                     {'number': '2', 'question': 'Find speed'}])
        self.assertEqual(sizes, [((80, 15), (255, 255)), ((80, 20), (255, 255))])
        self.assertEqual([(segment.question_number, segment.text) for segment in result.segments], [('1', '−٤ N')])
        self.assertAlmostEqual(result.segments[0].bounding_box.y, .3)
        self.assertEqual([item.segment_indices for item in result.answer_regions], [[0], []])
        self.assertFalse(result.coverage_reported_complete)

        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                return_value='−٤ N') as raw:
            single = extract_template_page(aligned, [{'number': '1', 'question': 'Find force'}])
        self.assertEqual(raw.call_args.kwargs['local_context_limit'], 1536)
        self.assertEqual(single.segments[0].text, '−٤ N')
        self.assertEqual(single.segments[0].legibility, 'partial')
        self.assertTrue(single.coverage_reported_complete)

    def test_verified_template_submission_reads_boxes_and_preserves_roster_match(self):
        from services.inference_profiles import LOCAL_PROFILE, local_profile, profile_scope
        from services.template_alignment_service import AlignedPage
        from services.answer_location_service import automatic_locations
        from models import ProcessingJob

        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        layout = AlignedPage(0, 0, np.full((100, 100, 3), 255, dtype=np.uint8), np.eye(3), (100, 100), [
            {'question_number': '1', 'pixels': [10, 30, 90, 45]},
        ])
        with tempfile.TemporaryDirectory() as directory, sessionmaker(bind=engine)() as db:
            paper = Path(directory, 'paper.pdf')
            original = b'%PDF-synthetic fixture'
            paper.write_bytes(original)
            submission = Submission(id='verified-paper', institution_id='institution', exam_id='exam',
                                    original_file_path=str(paper), status='uploaded', page_count=1,
                                    student_id='roster-id', identity_status='matched')
            job = ProcessingJob(id='ocr-job', institution_id='institution', submission_id=submission.id,
                                job_type='ocr_submission', status='processing', payload={})
            db.add_all([submission, Question(id='q1', institution_id='institution', exam_id='exam',
                        question_number='1', question_text='Find force', max_score=2, order_index=1, rubric_json={}), job])
            db.commit()
            crop = json.dumps({'1': {'text': '−٤ N', 'language': 'mixed', 'legibility': 'clear', 'has_math': False}})
            with profile_scope(local_profile(LOCAL_PROFILE)), \
                    patch('services.template_review_service.check_template', return_value={0: layout}), \
                    patch('services.ocr_service._split_pdf', return_value=[b'original page image']) as split_pdf, \
                    patch('services.ocr_service.extract_page') as full_page, \
                    patch('services.ocr_service.generate', return_value=crop) as read_box, \
                    patch('services.answer_location_service.locate_answers') as locate:
                with patch('services.scan_intake_service.grading_ownership_blocker', return_value='Page ownership changed'):
                    with self.assertRaisesRegex(ValueError, 'Page ownership changed'):
                        process_submission(submission.id, db, processing_job_id=job.id)
                split_pdf.return_value = [b'original page image', b'unverified extra page']
                with self.assertRaisesRegex(ValueError, 'does not cover every original page'):
                    process_submission(submission.id, db, processing_job_id=job.id)
                read_box.assert_not_called()
                self.assertEqual(db.query(AnswerSource).count(), 0)
                self.assertEqual(job.payload, {})
                split_pdf.return_value = [b'original page image']
                process_submission(submission.id, db, processing_job_id=job.id)
                automatic_locations(job, db, lambda *_: None)
            read_box.assert_called_once()
            locate.assert_not_called()
            full_page.assert_not_called()
            self.assertEqual((submission.student_id, submission.identity_status), ('roster-id', 'matched'))
            source = db.query(AnswerSource).one()
            self.assertEqual((source.page_index, source.extracted_text), (0, '−٤ N'))
            self.assertEqual(source.ocr_segment['mapping_method'], 'verified_template')
            self.assertEqual(paper.read_bytes(), original)
            self.assertEqual(job.payload['template_crop_submission_ids'], [submission.id])

    def test_printed_prompt_read_reuses_only_a_clean_local_replacement(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope

        box = {'x': .1, 'y': .2, 'width': .7, 'height': .1}
        stem = 'Which of the following is the SI unit of force?'
        segment = {'question_number': '1', 'text': f'{stem}\nA. joule\nB. newton\nB',
                   'language': 'en', 'legibility': 'clear', 'has_math': False, 'bounding_box': box}
        first = {'page_language': 'en', 'segments': [segment], 'identity_legibility': 'not_found',
                 'answer_regions': [{'bounding_box': box, 'segment_indices': [0]}],
                 'coverage_reported_complete': True}
        focused = {'answers': {'1': {key: value for key, value in {**segment, 'text': 'B'}.items()
                                     if key != 'question_number'}}, 'page_language': 'en',
                   'page_role': 'answers', 'identity_legibility': 'not_found', 'student_name': None,
                   'student_id': None, 'untranscribed_region': None}
        with Image.new('RGB', (25, 35), 'white') as page, io.BytesIO() as buffer:
            page.save(buffer, format='PNG')
            data = buffer.getvalue()
        context = [{'number': '1', 'question': stem}]
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                side_effect=[json.dumps(first), json.dumps(focused)]) as read:
            result = extract_page(data, ['1'], question_context=context)
        self.assertNotIn(stem, read.call_args_list[0].kwargs['contents'][0])
        self.assertNotIn(stem, read.call_args_list[1].kwargs['contents'][0])
        self.assertEqual([(item.content_role, item.text) for item in result.segments],
                         [('printed_prompt', segment['text']), ('answer', 'B')])
        self.assertEqual([region.segment_indices for region in result.answer_regions], [[1]])
        self.assertFalse(result.coverage_reported_complete)

        focused['answers']['1']['text'] = stem
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                side_effect=[json.dumps(first), json.dumps(focused)]):
            result = extract_page(data, ['1'], question_context=context)
        self.assertEqual([item.content_role for item in result.segments], ['printed_prompt'])
        self.assertEqual([region.segment_indices for region in result.answer_regions], [[]])
        self.assertFalse(result.coverage_reported_complete)

    def test_capacity_fallback_bounds_output_to_configured_question_slots(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
        from services.inference_service import LocalInferenceCapacityError

        box = {'x':.1, 'y':.3, 'width':.5, 'height':.1}
        result = {'answers':{'1':None,'3':{'text':'القوة 13 N','bounding_box':box,'language':'mixed',
                                      'legibility':'clear','has_math':False}},
                  'untranscribed_region':{'x':.2,'y':.5,'width':.2,'height':.1},'page_language':'mixed',
                  'page_role':'answers','student_name':None,'student_id':None,'identity_legibility':'not_found'}
        with Image.new('RGB', (25, 35), 'white') as page, io.BytesIO() as buffer:
            page.save(buffer,format='PNG')
            with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate',
                    side_effect=[LocalInferenceCapacityError('Synthetic limit'),json.dumps(result)]) as generate:
                parsed = extract_page(buffer.getvalue(),known_question_numbers=['1','3'])
        self.assertEqual(generate.call_count,2)
        schema=generate.call_args.kwargs['response_schema']['properties']['answers']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['required'],['1','3'])
        self.assertEqual([(s.question_number,s.text) for s in parsed.segments],[('3','القوة 13 N')])
        self.assertEqual([r.segment_indices for r in parsed.answer_regions],[[0],[]])
        self.assertFalse(parsed.coverage_reported_complete)

    def test_capacity_fallback_reads_both_sections_and_restores_page_coordinates(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, local_profile, profile_scope
        from services.inference_service import LocalInferenceCapacityError

        with Image.new('RGB', (200, 300), 'white') as page, io.BytesIO() as buffer:
            draw = ImageDraw.Draw(page)
            draw.rectangle((22, 40, 165, 70), fill='blue')
            draw.rectangle((25, 200, 165, 225), fill='blue')
            page.save(buffer, format='PNG')
            image_bytes = buffer.getvalue()
        box = {'x': .1, 'y': .2, 'width': .7, 'height': .1}

        def section(label):
            return json.dumps({'page_language':'en', 'identity_legibility':'not_found', 'page_role':'answers',
                'segments':[{'question_number':label, 'text':f'work {label}', 'language':'en',
                             'legibility':'clear', 'has_math':False, 'bounding_box':box}],
                'answer_regions':[{'bounding_box':box, 'segment_indices':[0, 12]}],
                'coverage_reported_complete':True})

        sizes = []
        outputs = iter([LocalInferenceCapacityError('Synthetic limit'), section('1'), section('2')])

        def read(**request):
            sizes.append(request['contents'][1].size)
            item = next(outputs)
            if isinstance(item, Exception):
                raise item
            return item

        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), patch('services.ocr_service.generate', side_effect=read):
            parsed = extract_page(image_bytes)
        self.assertEqual(sizes, [(200, 300), (200, 150), (200, 150)])
        self.assertEqual([segment.question_number for segment in parsed.segments], ['1','2'])
        self.assertAlmostEqual(parsed.segments[0].bounding_box.y, .1)
        self.assertAlmostEqual(parsed.segments[1].bounding_box.y, .6)
        self.assertEqual([region.segment_indices for region in parsed.answer_regions], [[0,-1],[1,-1]])
        self.assertFalse(parsed.coverage_reported_complete)

    def test_native_page_read_recovers_output_headroom_without_changing_evidence(self):
        from services.inference_profiles import FULL_LOCAL_PROFILE, VISION_MODEL, VISION_NUM_CTX, local_profile, profile_scope

        with Image.new('RGB', (20, 30), 'white') as page, io.BytesIO() as buffer:
            page.save(buffer, format='PNG')
            image_bytes = buffer.getvalue()
        first_limit = VISION_NUM_CTX // 4
        prompt_tokens = VISION_NUM_CTX // 2 + 69
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'length',
                    'prompt_eval_count': prompt_tokens, 'eval_count': first_limit,
                    'message': {'content': '{"segments":['}}
        box = {'x': 60, 'y': 100, 'width': 610, 'height': 90}
        complete = {'page_language': 'mixed', 'identity_legibility': 'not_found', 'page_role':'answers',
                    'coordinate_scale': 'normalized_1000', 'segments': [{'question_number':'3a', 'text':'القوة 13 N',
                        'language':'mixed', 'legibility':'clear', 'has_math':False, 'bounding_box':box}],
                    'answer_regions':[{'bounding_box':box, 'segment_indices':[0]}], 'coverage_reported_complete':True}
        finished = {**response, 'done_reason':'stop', 'message':{'content':json.dumps(complete, ensure_ascii=False)}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=[response, finished]) as send:
            parsed = extract_page(image_bytes, known_question_numbers=['3'])
        first, second = [call.kwargs['body'] for call in send.call_args_list]
        self.assertEqual(second, {**first, 'options': {**first['options'], 'num_predict': VISION_NUM_CTX - prompt_tokens}})
        self.assertEqual(first['format']['properties']['coordinate_scale']['const'], 'normalized_1000')
        self.assertIn('AVAILABLE QUESTION LABELS FOR THIS EXAM: 3', first['messages'][0]['content'])
        self.assertEqual(len(first['messages'][0]['images']), 1)
        self.assertFalse(first['truncate'])
        self.assertFalse(first['shift'])
        self.assertEqual(parsed.segments[0].text, 'القوة 13 N')
        self.assertEqual(parsed.segments[0].bounding_box.y, .1)
        self.assertEqual(parsed.answer_regions[0].segment_indices, [0])

    def test_page_reading_retries_coordinates_outside_the_normalized_scale(self):
        page = {"page_language": "en", "identity_legibility": "not_found", "segments": [],
                "answer_regions": [{"bounding_box": {"x": 800, "y": 340, "width": 100, "height": 40}}]}
        invalid = json.dumps(page)
        page["answer_regions"][0]["bounding_box"] = {"x": .8, "y": .34, "width": .1, "height": .04}
        valid = json.dumps(page)
        with patch("services.ocr_service.Image.open"), \
             patch("services.ocr_service.generate", side_effect=[invalid, valid]) as generate:
            result = extract_page(b"synthetic")
        self.assertEqual(generate.call_count, 2)
        self.assertIn('declare "normalized_1000"', generate.call_args.kwargs["contents"][0])
        self.assertEqual(result.answer_regions[0].bounding_box.x, .8)

    def test_page_reading_normalizes_only_explicit_thousandths(self):
        box = {"x": 800, "y": 340, "width": 100, "height": 40}
        page = {"page_language": "en", "identity_legibility": "not_found",
                "coordinate_scale": "normalized_1000", "segments": [
                    {"text": "synthetic", "language": "en", "legibility": "clear",
                     "has_math": False, "bounding_box": box}],
                "answer_regions": [{"bounding_box": box, "segment_indices": [0]}]}
        with patch("services.ocr_service.Image.open"), \
             patch("services.ocr_service.generate", return_value=json.dumps(page)) as generate:
            result = extract_page(b"synthetic")
        generate.assert_called_once()
        self.assertEqual(result.segments[0].bounding_box.x, .8)
        self.assertEqual(result.answer_regions[0].bounding_box.height, .04)

    def test_page_reading_does_not_accept_out_of_bounds_boxes_after_retry(self):
        invalid = json.dumps({"page_language": "en", "identity_legibility": "not_found", "segments": [],
                              "answer_regions": [{"bounding_box": {"x": .9, "y": .3, "width": .3, "height": .1}}]})
        with patch("services.ocr_service.Image.open"), \
             patch("services.ocr_service.generate", return_value=invalid) as generate:
            with self.assertRaisesRegex(ValueError, r"No extraction was saved\."):
                extract_page(b"synthetic")
        self.assertEqual(generate.call_count, 2)

    def test_whole_paper_reconciliation_corrects_strong_topic_conflict(self):
        questions = [
            Question(id="q1", question_number="1", question_text="Use NLTK stemmers and stopwords in Python"),
            Question(id="q2", question_number="2", question_text="Explain sound amplitude and spectral frequency"),
        ]
        def segment(label, value):
            return OCRSegment(question_number=label, text=value, language="en",
                              legibility="clear", has_math=False)
        pages = [OCRPageResult(page_language="en", identity_legibility="not_found", segments=[
            segment("2a", "sound amplitude and spectral frequency"),
            segment("3e", "from NLTK.stem import PorterStemmer; apply stemmers"),
            segment(None, "NLTK stopwords corpus"),
        ])]
        decisions = reconcile_paper(pages, questions, _normalize_question_number,
                                    _question_for_segment, _is_cover_mark)
        self.assertEqual(decisions[(0, 0)].question_id, "q2")
        self.assertEqual(decisions[(0, 1)].question_id, "q1")
        self.assertEqual(decisions[(0, 1)].method, "semantic_correction")
        self.assertEqual(decisions[(0, 2)].question_id, "q1")

    def test_unlabelled_continuation_requires_unanimous_page(self):
        questions = [Question(id=f"q{i}", question_number=str(i), question_text=f"Task {i}") for i in (1, 2)]
        def segment(label, value):
            return OCRSegment(question_number=label, text=value, language="en",
                              legibility="clear", has_math=False)
        page = OCRPageResult(page_language="en", identity_legibility="not_found", segments=[
            segment("1", "alpha result"), segment("2", "beta result"),
            segment(None, "more handwritten work"),
        ])
        decisions = reconcile_paper([page], questions, _normalize_question_number,
                                    _question_for_segment, _is_cover_mark)
        self.assertIsNone(decisions[(0, 2)].question_id)
        self.assertEqual(decisions[(0, 2)].candidates, ("1", "2"))

    def test_visual_mapping_quota_failure_is_non_destructive(self):
        page = OCRPageResult(page_language="en", identity_legibility="not_found", segments=[
            OCRSegment(question_number=None, text="unplaced answer", language="en",
                       legibility="clear", has_math=False),
        ])
        questions = [Question(id="q1", question_number="1", question_text="Explain the answer")]
        decisions = reconcile_paper([page], questions, _normalize_question_number,
                                    _question_for_segment, _is_cover_mark)
        with patch.dict(os.environ, {"OCR_MAPPING_SECOND_PASS_ENABLED": "true"}), \
             patch("services.ocr_service.Image.open") as image_open, \
             patch("services.ocr_service.generate", side_effect=RuntimeError("429 quota")):
            updated, failed = _visual_mapping_second_pass(decisions, [page], [b"image"], questions)
        self.assertTrue(failed)
        self.assertIsNone(updated[(0, 0)].question_id)
        image_open.assert_called_once()

    def test_visual_mapping_accepts_only_requested_configured_indices(self):
        page = OCRPageResult(page_language="en", identity_legibility="not_found", segments=[
            OCRSegment(question_number=None, text="unplaced answer", language="en",
                       legibility="clear", has_math=False),
        ])
        questions = [Question(id="q1", question_number="1", question_text="Explain the answer")]
        decisions = reconcile_paper([page], questions, _normalize_question_number,
                                    _question_for_segment, _is_cover_mark)
        response = '{"assignments":[{"page_index":0,"segment_index":0,"question_number":"1"},{"page_index":4,"segment_index":0,"question_number":"1"},{"page_index":0,"segment_index":1,"question_number":"9"}]}'
        with patch.dict(os.environ, {"OCR_MAPPING_SECOND_PASS_ENABLED": "true"}), \
             patch("services.ocr_service.Image.open"), \
             patch("services.ocr_service.generate", return_value=response):
            updated, failed = _visual_mapping_second_pass(decisions, [page], [b"image"], questions)
        self.assertFalse(failed)
        self.assertEqual(updated[(0, 0)].question_id, "q1")
        self.assertEqual(updated[(0, 0)].method, "visual_check")
        self.assertEqual(len(updated), 1)

    def test_quota_exhausted_after_primary_ocr_keeps_extraction_and_small_issue(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        with tempfile.TemporaryDirectory() as directory:
            paper = Path(directory) / "paper.pdf"
            paper.write_bytes(b"synthetic fixture")
            submission = Submission(id="quota-paper", institution_id="institution",
                                    exam_id="exam", original_file_path=str(paper),
                                    status="uploaded", page_count=1)
            question = Question(id="q1", institution_id="institution", exam_id="exam",
                                question_number="1", question_text="Explain the process",
                                max_score=2, rubric_json={"criteria": []}, order_index=1)
            db.add_all([submission, question])
            db.commit()
            page = OCRPageResult(page_language="en", identity_legibility="not_found",
                                 segments=[OCRSegment(question_number=None, text="unclear work",
                                                      language="en", legibility="partial",
                                                      has_math=False,
                                                      bounding_box={"x": .1, "y": .2, "width": .6, "height": .2})])
            with patch.dict(os.environ, {"OCR_MAPPING_SECOND_PASS_ENABLED": "true"}), \
                 patch("services.ocr_service._split_pdf", return_value=[b"image"]), \
                 patch("services.ocr_service.extract_page", return_value=page), \
                 patch("services.ocr_service.Image.open"), \
                 patch("services.ocr_service.generate", side_effect=RuntimeError("quota exceeded")):
                process_submission(submission.id, db)
            report = build_extraction_review(submission.id, db)
            self.assertEqual(report["submission"]["status"], "extracted")
            self.assertEqual(report["readiness"]["unmatched_segment_count"], 1)
            self.assertEqual(report["mapping_issues"][0]["page_number"], 1)
            self.assertEqual(report["mapping_issues"][0]["bounding_box"]["x"], .1)
            self.assertIn("Visual check unavailable", report["mapping_issues"][0]["reason"])
        db.close()

    def test_segment_accepts_normalized_evidence_box(self):
        segment = OCRSegment(
            question_number="2",
            text="SELECT * FROM COURSES",
            language="en",
            legibility="clear",
            has_math=False,
            bounding_box={"x": 0.1, "y": 0.2, "width": 0.8, "height": 0.3},
        )
        self.assertEqual(segment.bounding_box.x, 0.1)

    def test_segment_rejects_box_outside_page(self):
        with self.assertRaises(ValidationError):
            OCRSegment(
                question_number="2",
                text="answer",
                language="en",
                legibility="clear",
                has_math=False,
                bounding_box={"x": 0.8, "y": 0.2, "width": 0.3, "height": 0.3},
            )

    def test_subparts_map_to_configured_parent_without_mapping_other_questions(self):
        lookup = {"1": "q1", "2": "q2", "3": "q3"}
        self.assertEqual(_question_for_segment("3e", lookup), ("3", "q3"))
        self.assertEqual(_question_for_segment("2c", lookup), ("2", "q2"))
        self.assertEqual(_question_for_segment("4a", lookup), (None, None))

    def test_score_only_identity_page_fallback_does_not_drop_numeric_quiz_page(self):
        marks = [
            OCRSegment(question_number=str(index), text=str(score), language="en",
                       legibility="clear", has_math=False)
            for index, score in enumerate((7, 3, 9, 19), start=1)
        ]
        cover = OCRPageResult(page_language="en", segments=marks,
                              student_name="Example Student", student_id="S123",
                              identity_legibility="clear")
        self.assertTrue(_is_cover_mark(marks[0], cover, 4, 0))
        self.assertFalse(_is_cover_mark(marks[0], cover, 1, 0))
        self.assertFalse(_is_cover_mark(marks[0], cover, 4, 1))
        cover.segments.append(OCRSegment(question_number="1", text="working shown",
                                         language="en", legibility="clear", has_math=False))
        self.assertFalse(_is_cover_mark(marks[0], cover, 4, 0))

    def test_cover_marks_are_excluded_and_subparts_reach_correct_parent(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        with tempfile.TemporaryDirectory() as directory:
            paper = Path(directory) / "synthetic.pdf"
            paper.write_bytes(b"synthetic test fixture")
            submission = Submission(
                id="ocr-paper", institution_id="institution", exam_id="exam",
                original_file_path=str(paper), status="uploaded",
                identity_status="unmatched_blank", page_count=2,
            )
            questions = [
                Question(id=f"q{number}", institution_id="institution", exam_id="exam",
                         question_number=str(number), question_text=f"Question {number}",
                         max_score=10, rubric_json={"criteria": []}, order_index=number)
                for number in (1, 2, 3)
            ]
            db.add_all([submission, *questions])
            db.commit()

            def segment(number, value, role="answer"):
                return OCRSegment(question_number=number, text=value, language="en",
                                  legibility="clear", has_math=False, content_role=role)

            cover = OCRPageResult(page_language="en", student_name="Example Student",
                                  student_id="S123", identity_legibility="clear", page_role="cover",
                                  segments=[segment("2", "7"), segment(None, "19")])
            answers = OCRPageResult(page_language="en", student_name=None, student_id=None,
                                    identity_legibility="not_found", page_role="answers",
                                    segments=[segment("1a", "NLTK corpus"),
                                              segment("2b", "spectral features"),
                                              segment("3e", "sentiment model"),
                                              segment("3", "9/10", "marking")])
            with patch("services.ocr_service._split_pdf", return_value=[b"first", b"second"]), \
                 patch("services.ocr_service.extract_page", side_effect=[cover, answers]):
                process_submission(submission.id, db)
            report = build_extraction_review(submission.id, db)
            rows = {row["question"]["question_number"]: row for row in report["questions"]}
            self.assertEqual(rows["1"]["answer"]["raw_ocr_text"], "NLTK corpus")
            self.assertEqual(rows["2"]["answer"]["raw_ocr_text"], "spectral features")
            self.assertEqual(rows["3"]["answer"]["raw_ocr_text"], "sentiment model")
            self.assertEqual(report["readiness"]["unmatched_segment_count"], 0)
            self.assertEqual(len(report["excluded_segments"]), 3)
            self.assertTrue(report["readiness"]["bulk_grading_allowed"])
        db.close()

    def test_reprocess_preserves_old_mapping_if_provider_fails_then_replaces_once(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        with tempfile.TemporaryDirectory() as directory:
            paper = Path(directory) / "synthetic.pdf"
            paper.write_bytes(b"synthetic test fixture")
            submission = Submission(
                id="redo-paper", institution_id="institution", exam_id="exam",
                original_file_path=str(paper), status="extracted", page_count=2,
                identity_status="unmatched_blank",
            )
            question = Question(id="redo-q", institution_id="institution", exam_id="exam",
                                question_number="1", question_text="Explain", max_score=2,
                                rubric_json={"criteria": []}, order_index=1)
            answer = Answer(id="old-answer", institution_id="institution",
                            submission_id=submission.id, question_id=question.id,
                            raw_ocr_text="old OCR", ocr_legibility="clear")
            source = AnswerSource(id="old-source", answer_id=answer.id, page_index=1,
                                  segment_index=0, question_number="1",
                                  extracted_text="old OCR", has_math=False,
                                  ocr_segment={"question_number": "1"})
            db.add_all([submission, question, answer, source])
            db.commit()
            page = OCRPageResult(
                page_language="en", student_name=None, student_id=None,
                identity_legibility="not_found", segments=[OCRSegment(
                    question_number="1", text="new OCR", language="en",
                    legibility="clear", has_math=False,
                )],
            )
            with patch("services.ocr_service._split_pdf", return_value=[b"first", b"second"]), \
                 patch("services.ocr_service.extract_page", side_effect=[page, RuntimeError("quota")]):
                with self.assertRaisesRegex(RuntimeError, "quota"):
                    process_submission(submission.id, db, reprocess=True)
            self.assertEqual(db.query(Answer).filter_by(submission_id=submission.id).one().raw_ocr_text, "old OCR")
            self.assertEqual(db.query(AnswerSource).filter_by(answer_id="old-answer").count(), 1)
            self.assertEqual(db.get(Submission, submission.id).status, "extracted")

            with patch("services.ocr_service._split_pdf", return_value=[b"first", b"second"]), \
                 patch("services.ocr_service.extract_page", side_effect=[page, OCRPageResult(
                     page_language="en", student_name=None, student_id=None,
                     identity_legibility="not_found", segments=[],
                 )]):
                process_submission(submission.id, db, reprocess=True)
            self.assertEqual(db.query(Answer).filter_by(submission_id=submission.id).one().raw_ocr_text, "new OCR")
            self.assertEqual(db.query(AnswerSource).filter_by(answer_id="old-answer").count(), 0)
            self.assertEqual(db.query(AnswerSource).count(), 1)
            self.assertEqual(db.get(Submission, submission.id).status, "extracted")
            submission.student_id = "verified-student"
            submission.identity_status = "matched"
            submission.extracted_student_name = "Verified Name"
            submission.extracted_student_number = "S999"
            db.commit()
            ocr_with_different_name = OCRPageResult(
                page_language="en", student_name="Unverified OCR", student_id="S000",
                identity_legibility="clear", segments=[OCRSegment(
                    question_number="1", text="new OCR", language="en",
                    legibility="clear", has_math=False,
                )],
            )
            with patch("services.ocr_service._split_pdf", return_value=[b"first", b"second"]), \
                 patch("services.ocr_service.extract_page", side_effect=[
                     ocr_with_different_name, OCRPageResult(
                         page_language="en", student_name=None, student_id=None,
                         identity_legibility="not_found", segments=[],
                     ),
                 ]):
                process_submission(submission.id, db, reprocess=True)
            self.assertEqual(submission.extracted_student_name, "Verified Name")
            self.assertEqual(submission.extracted_student_number, "S999")
            self.assertEqual(db.query(AnswerSource).count(), 1)
            saved_answer = db.query(Answer).filter_by(submission_id=submission.id).one()
            saved_answer.score = 1
            db.commit()
            with self.assertRaisesRegex(ValueError, "recorded grades"):
                assert_reprocessing_allowed(submission, db)
        db.close()


if __name__ == "__main__":
    unittest.main()
