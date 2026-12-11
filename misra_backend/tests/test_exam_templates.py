import io
import json
import os
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import cv2
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault('DB_URL', 'sqlite://')

from database import Base, get_db
from models import (Answer, Batch, Course, CourseEnrollment, Exam, ExamTemplateVersion, GradingRun, Institution,
                    ProcessingJob, Question, ScanIntake, Student, Submission, SubmissionTemplate, User)
from routers import exam_setup, exams, grading, review_resolution
from services.auth_dependencies import require_instructor
from services.exam_template_service import template_for_submission


def paper(page_count, width=595, ids=None):
    writer = PdfWriter()
    for index in range(page_count):
        page = writer.add_blank_page(width=width, height=842)
        if ids and ids[index]:
            name = NameObject
            page[name('/Resources')] = DictionaryObject({name('/Font'): DictionaryObject({
                name('/F1'): DictionaryObject({name('/Type'): name('/Font'), name('/Subtype'): name('/Type1'),
                                              name('/BaseFont'): name('/Helvetica')})})})
            stream = DecodedStreamObject()
            stream.set_data(f'BT /F1 12 Tf 40 800 Td (Student ID: {ids[index]}) Tj ET'.encode('ascii'))
            page.replace_contents(stream)
    target = io.BytesIO()
    writer.write(target)
    return target.getvalue()


def outline(expected_version=0, *, question='1', width=.7):
    return {'expected_version': expected_version, 'pages': [
        {'regions': [{'question_number': question, 'box': {'x': .1, 'y': .4, 'width': width, 'height': .2}}]},
        {},
    ]}


class PageAlignmentTests(unittest.TestCase):
    def test_printed_feature_counts_once_even_when_multiple_scan_features_match(self):
        from services.template_alignment_service import _match

        coordinates = [(10, 10), (90, 10), (90, 90), (10, 90)]
        blank = [cv2.KeyPoint(x, y, 1) for x, y in coordinates]
        scan = [*blank, cv2.KeyPoint(11, 11, 1)]
        pairs = [[cv2.DMatch(i, i % 4, 5 + i), cv2.DMatch(i, (i + 1) % 4, 20)] for i in range(5)]
        matcher = Mock()
        matcher.knnMatch.return_value = pairs
        image = np.full((100, 100, 3), 255, dtype=np.uint8)
        descriptors = np.ones((5, 32), dtype=np.uint8)

        result = _match((scan, descriptors), (blank, descriptors[:4]), image, image, matcher)
        self.assertEqual((result.matches, result.inliers), (4, 4))


class ExamTemplateTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        with self.Session() as db:
            db.add_all([
                Institution(id='school', name='Synthetic school'),
                Institution(id='other', name='Other school'),
                User(id='teacher', institution_id='school', email='teacher@example.test', hashed_password='unused'),
                User(id='stranger', institution_id='other', email='stranger@example.test', hashed_password='unused'),
                Course(id='course', institution_id='school', teacher_id='teacher', course_code='SYN', title='Synthetic'),
                Exam(id='exam', institution_id='school', course_id='course', title='Synthetic quiz'),
                Question(id='q1', institution_id='school', exam_id='exam', question_number='1',
                         question_text='Synthetic question', max_score=3, order_index=1, rubric_json={}),
            ])
            db.commit()
        folders = TemporaryDirectory()
        self.addCleanup(folders.cleanup)
        self.templates = Path(folders.name) / 'templates'
        self.uploads = Path(folders.name) / 'uploads'
        for patcher in (
            patch('services.exam_template_service.TEMPLATE_DIR', self.templates),
            patch.object(exams, 'UPLOAD_DIR', self.uploads),
            patch('services.exam_setup_service.require_ready'),
            patch.object(exams, 'create_processing_job', return_value=(Mock(id='job'), True)),
            patch.object(exams, 'job_to_dict', return_value={'id': 'job'}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        def database():
            with self.Session() as db:
                yield db

        def instructor():
            with self.Session() as db:
                return db.get(User, self.actor)

        self.actor = 'teacher'
        app = FastAPI()
        app.include_router(exam_setup.router)
        app.include_router(exams.router)
        app.include_router(grading.router)
        app.include_router(review_resolution.router)
        app.dependency_overrides[get_db] = database
        app.dependency_overrides[require_instructor] = instructor
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.blank = paper(2)
        self.url = '/api/exams/exam/templates'
        self.preview_url = '/api/exams/exam/batch-split-preview'

    def confirm(self, shape, pdf=None):
        return self.client.post(self.url, data={'outline': json.dumps(shape)},
                                files={'blank_exam': ('blank.pdf', pdf or self.blank, 'application/pdf')})

    def test_versions_are_immutable_repeatable_and_tenant_scoped(self):
        self.assertIsNone(self.client.get(self.url + '/current').json())
        approval = self.confirm(outline())
        self.assertEqual(approval.status_code, 200, approval.text)
        first = approval.json()
        self.assertEqual(self.confirm(outline()).json(), first)
        self.assertEqual(len(list(self.templates.glob('*.pdf'))), 1)
        self.assertEqual(self.confirm(outline(width=.6)).status_code, 409)
        second = self.confirm(outline(1, width=.6)).json()
        self.assertEqual(second['version_number'], 2)
        self.assertEqual(self.client.get(self.url + '/current').json(), second)
        with self.Session() as db:
            self.assertEqual(db.get(ExamTemplateVersion, first['id']).manifest['pages'][0]['regions'][0]['box']['width'], .7)
        pdf_url = f"{self.url}/{first['id']}/pdf"
        self.assertEqual(self.client.get(pdf_url).content, self.blank)
        self.actor = 'stranger'
        self.assertEqual(self.client.get(pdf_url).status_code, 404)
        self.assertEqual(self.confirm(outline(2)).status_code, 404)

    def test_invalid_outline_leaves_no_template_or_file(self):
        self.assertEqual(self.confirm(outline(question='99')).status_code, 422)
        self.assertEqual(self.confirm(outline(), pdf=paper(1)).status_code, 422)
        self.assertIsNone(self.client.get(self.url + '/current').json())
        self.assertFalse(list(self.templates.glob('*.pdf')))

    def test_damaged_blank_cannot_be_used_for_a_preview(self):
        version = self.confirm(outline()).json()
        next(self.templates.glob('*.pdf')).write_bytes(paper(1))
        pdf_url = f"{self.url}/{version['id']}/pdf"
        self.assertEqual(self.client.get(pdf_url).status_code, 410)
        with patch('services.batch_split_service.analyze_pdf') as fallback:
            response = self.client.post('/api/exams/exam/batch-split-preview',
                                        files={'file': ('scan.pdf', self.blank, 'application/pdf')})
        self.assertEqual(response.status_code, 410, response.text)
        fallback.assert_not_called()

    def test_preview_and_upload_bind_each_paper_to_its_confirmed_version(self):
        first = self.confirm(outline()).json()
        file = ('scan.pdf', paper(4), 'application/pdf')
        with patch('services.batch_split_service.analyze_with_template',
                   return_value={'page_ranges': [[1, 2], [3, 4]]}) as analyze:
            preview = self.client.post('/api/exams/exam/batch-split-preview', files={'file': file})
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(preview.json()['template_id'], first['id'])
            self.assertEqual(analyze.call_args.args[1], 4)
            self.assertEqual(analyze.call_args.args[3], self.blank)
        self.assertFalse(list(self.uploads.glob('*.pdf')))

        single = self.client.post('/api/upload-exam', data={'exam_id': 'exam'},
                                  files={'file': ('paper.pdf', paper(2, ids=['001', '001']), 'application/pdf')})
        self.assertEqual(single.status_code, 202, single.text)
        paper_id = single.json()['submission']['id']
        second = self.confirm(outline(1, width=.6)).json()
        data = {'exam_id': 'exam', 'page_ranges': '[[1, 2], [3, 4]]', 'template_id': first['id']}
        self.assertEqual(self.client.post('/api/upload-batch', data=data, files={'files': file}).status_code, 409)
        bypass = self.client.post('/api/upload-batch', data=dict(data, template_id=second['id']), files={'files': file})
        self.assertEqual(bypass.status_code, 409, bypass.text)
        self.assertEqual(self.client.post('/api/upload-batch', data={'exam_id':'exam','pages_per_student':2}, files={'files':file}).status_code, 409)
        self.assertEqual(self.client.post('/api/upload-exam', data={'exam_id':'exam'}, files={'file':file}).status_code, 409)
        labelled = paper(4, ids=['001', '001', '002', '002'])
        with patch.object(exams, 'dispatch_processing_job', side_effect=lambda job, db: job):
            batch = self.accept_preview(self.saved_preview(labelled, existing_files=True), labelled)
        self.assertEqual(batch.status_code, 202, batch.text)
        self.assertEqual(batch.json()['total_submissions'], 2)
        with self.Session() as db:
            self.assertEqual(db.get(SubmissionTemplate, paper_id).template_id, first['id'])
            bound, _ = template_for_submission(db, db.get(Submission, paper_id))
            self.assertEqual(bound.pages[0].regions[0].box.width, .7)
            self.assertEqual(db.query(SubmissionTemplate).filter_by(template_id=second['id']).count(), 2)

    def saved_preview(self, pdf, *, existing_files=False):
        with patch('services.batch_split_service.analyze_with_template', return_value={
            'page_ranges': [[1, 2], [3, 4]], 'page_count': 4, 'template_pages': [1, 2, 1, 2],
        }):
            response = self.client.post(self.preview_url, data={'save_for_confirmation': 'true'},
                                        files={'file': ('scan.pdf', pdf, 'application/pdf')})
        self.assertEqual(response.status_code, 200, response.text)
        if not existing_files:
            self.assertFalse(list(self.uploads.glob('*.pdf')))
        return self.preview_url + '/' + response.json()['preview_id']

    def accept_preview(self, url, pdf, *, ranges='[[1, 2], [3, 4]]', checked='true'):
        return self.client.post(url + '/confirm', data={'page_ranges': ranges, 'ownership_confirmed': checked},
                                files={'file': ('scan.pdf', pdf, 'application/pdf')})

    def test_confirm_checks_scan_and_ownership_then_commits_one_batch(self):
        template_id = self.confirm(outline()).json()['id']
        scan = paper(4, ids=['001', '001', '002', '002'])
        url = self.saved_preview(scan)
        self.assertEqual(self.client.get(url).json()['template_pages'], [1, 2, 1, 2])
        self.actor = 'stranger'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.accept_preview(url, scan).status_code, 404)
        self.actor = 'teacher'
        self.assertEqual(self.accept_preview(url, scan, checked='false').status_code, 422)
        self.assertEqual(self.accept_preview(url, scan, ranges='[[1,2],[4,4]]').status_code, 422)
        self.assertEqual(self.accept_preview(url, paper(4, width=600)).status_code, 409)

        with patch.object(exams, 'dispatch_processing_job', side_effect=lambda job, db: job) as dispatch:
            corrected = '[[1,3],[4,4]]'
            self.assertEqual(self.accept_preview(url, scan, ranges=corrected).status_code, 422)
            accepted = self.accept_preview(url, scan)
            self.assertEqual(accepted.status_code, 202, accepted.text)
            self.assertEqual(self.accept_preview(url, scan).json(), accepted.json())
            self.assertEqual(self.accept_preview(url, scan, ranges=corrected).status_code, 409)
        dispatch.assert_called_once()

        self.assertEqual(self.client.get(url).json()['confirmed_page_ranges'], [[1, 2], [3, 4]])
        self.assertEqual(len(list(self.uploads.glob('*.pdf'))), 3)
        with self.Session() as db:
            intake = db.query(ScanIntake).one()
            job = db.query(ProcessingJob).one()
            self.assertEqual(intake.job_id, job.id)
            self.assertEqual(db.query(Batch).one().total_count, 2)
            self.assertEqual((self.uploads / intake.confirmation['original_pdf']).read_bytes(), scan)
            papers = [db.get(Submission, paper_id) for paper_id in job.payload['submission_ids']]
            self.assertEqual([saved.page_count for saved in papers], [2, 2])
            self.assertTrue(all(db.get(SubmissionTemplate, saved.id).template_id == template_id for saved in papers))

    def test_confirm_rejects_stale_template_and_keeps_files_for_failed_queue(self):
        self.assertEqual(self.confirm(outline()).status_code, 200)
        scan = paper(4, ids=['001', '001', '002', '002'])
        stale = self.saved_preview(scan)
        self.assertEqual(self.confirm(outline(1, width=.6)).status_code, 200)
        self.assertEqual(self.accept_preview(stale, scan).status_code, 409)
        self.assertFalse(list(self.uploads.glob('*.pdf')))
        current = self.saved_preview(scan)
        with patch('services.job_queue_service.queue_for', side_effect=RuntimeError('Synthetic Redis outage')) as queue:
            response = self.accept_preview(current, scan)
            self.assertEqual(response.status_code, 202, response.text)
            self.assertEqual(self.accept_preview(current, scan).json(), response.json())
        queue.assert_called_once()
        with self.Session() as db:
            self.assertEqual(db.query(ProcessingJob).one().status, 'failed')
            self.assertEqual(db.query(Batch).count(), 1)
        self.assertEqual(len(list(self.uploads.glob('*.pdf'))), 3)

    def test_mixed_and_unlabelled_pages_cannot_be_confirmed_or_uploaded_as_one_paper(self):
        self.assertEqual(self.confirm(outline()).status_code, 200)
        for ids, issue in [(['001','002','002','001'], 'conflicting_page_owners'),
                           (['001',None,'002','---'], 'missing_page_owner'),
                           (['001','001','001','001'], 'duplicate_page_owner')]:
            scan = paper(4, ids=ids)
            preview = self.saved_preview(scan)
            response = self.client.get(preview).json()
            self.assertEqual(response['ownership_issues'][0]['code'], issue)
            self.assertNotIn('page_student_ids', response)
            self.assertEqual(self.accept_preview(preview, scan).status_code, 422)
            if issue != 'duplicate_page_owner':
                single = self.client.post('/api/upload-exam', data={'exam_id':'exam'},
                    files={'file':('split.pdf', paper(2, ids=ids[:2]), 'application/pdf')})
                self.assertEqual(single.status_code, 422)
        self.assertFalse(list(self.uploads.glob('*.pdf')))
        with self.Session() as db:
            self.assertEqual(db.query(Submission).count(), 0)
            self.assertEqual(db.query(ProcessingJob).count(), 0)

    def test_raster_ownership_requires_matching_pages_and_enrollment_and_persists_to_grading(self):
        import numpy as np
        from services.scan_intake_service import grading_ownership_blocker
        from services.template_alignment_service import page_fingerprint

        def make_pdf(widths):
            writer = PdfWriter()
            for width in widths:
                writer.add_blank_page(width=width, height=842)
            target = io.BytesIO()
            writer.write(target)
            return target.getvalue()

        def render(data):
            return [np.array([int(page.mediabox.width)]) for page in PdfReader(io.BytesIO(data)).pages]

        self.assertEqual(self.confirm(outline()).status_code, 200)
        with self.Session() as db:
            db.add_all([Student(id='a', institution_id='school', student_number='001', full_name='Student A'),
                        Student(id='b', institution_id='school', student_number='002', full_name='Student B'),
                        Student(id='not-enrolled', institution_id='school', student_number='003', full_name='Student C')])
            db.add_all([CourseEnrollment(course_id='course', student_id='a'),
                        CourseEnrollment(course_id='course', student_id='b')])
            db.commit()

        clean = make_pdf([591, 592, 593, 594])
        swapped = make_pdf([591, 594, 593, 592])
        proposal = {'page_ranges': [[1, 2], [3, 4]], 'page_count': 4, 'template_pages': [1, 2, 1, 2]}

        def preview(pdf):
            with patch('services.batch_split_service.analyze_with_template', return_value={**proposal,
                       'page_fingerprints': [page_fingerprint(page) for page in render(pdf)]}):
                response = self.client.post(self.preview_url, data={'save_for_confirmation':'true'},
                                            files={'file':('raster.pdf', pdf, 'application/pdf')})
            self.assertEqual(response.status_code, 200, response.text)
            data = response.json()
            self.assertNotIn('page_fingerprints', data)
            return f"{self.preview_url}/{data['preview_id']}"

        def verify(url, first, student, reference):
            return self.client.put(f'{url}/papers/{first}/ownership',
                                   data={'student_id': student, 'reference_confirmed': 'true'},
                                   files={'file': ('reference.pdf', reference, 'application/pdf')})

        with patch('services.template_alignment_service.render_pages', side_effect=render):
            bad = preview(swapped)
            self.assertEqual(verify(bad, 1, 'a', make_pdf([591,592])).status_code, 422)
            self.assertEqual(verify(bad, 3, 'b', make_pdf([593,594])).status_code, 422)
            self.assertEqual(self.accept_preview(bad, swapped).status_code, 422)
            partial = preview(paper(4, ids=['001', None, None, None]))
            wrong_roster = verify(partial, 1, 'b', make_pdf([595,595]))
            self.assertEqual(wrong_roster.status_code, 422)
            self.assertIn('differs from the readable ID', wrong_roster.json()['detail'])
            good = preview(clean)
            self.assertEqual([row['number'] for row in self.client.get(good + '/roster').json()], ['001','002'])
            self.assertEqual(verify(good, 1, 'not-enrolled', make_pdf([591,592])).status_code, 422)
            self.assertEqual(verify(good, 1, 'a', make_pdf([591,592])).status_code, 200)
            self.assertEqual(verify(good, 1, 'a', make_pdf([591,592])).status_code, 200)
            self.assertEqual(verify(good, 1, 'b', make_pdf([591,592])).status_code, 409)
            self.assertEqual(self.accept_preview(good, clean).status_code, 422)
            verified = verify(good, 3, 'b', make_pdf([593,594]))
            self.assertEqual(verified.status_code, 200, verified.text)
            self.assertEqual(verified.json()['ownership_issues'], [])
            self.assertNotIn('raster_proofs', verified.json())
            with patch.object(exams, 'dispatch_processing_job', side_effect=lambda job, db: job):
                response = self.accept_preview(good, clean)
            self.assertEqual(response.status_code, 202, response.text)
        with self.Session() as db:
            saved = db.query(Submission).order_by(Submission.student_id).all()
            self.assertEqual([submission.student_id for submission in saved], ['a','b'])
            for submission in saved:
                self.assertIsNone(grading_ownership_blocker(db, submission))
            Path(saved[0].original_file_path).write_bytes(make_pdf([591,594]))
            self.assertIsNotNone(grading_ownership_blocker(db, saved[0]))

    def test_preexisting_template_paper_with_mixed_owners_stops_before_grading_inference(self):
        from services.grading_service import grade_answer
        from services.scan_intake_service import ScanOwnershipRequired

        version = self.confirm(outline()).json()
        self.uploads.mkdir(exist_ok=True)
        path = self.uploads / 'legacy-mixed.pdf'
        path.write_bytes(paper(2, ids=['001', '002']))
        with self.Session() as db:
            db.add(Submission(id='mixed', exam_id='exam', institution_id='school',
                              original_file_path=str(path), page_count=2, status='extracted'))
            db.add(SubmissionTemplate(submission_id='mixed', template_id=version['id']))
            db.add(Answer(id='ans', institution_id='school', submission_id='mixed', question_id='q1',
                          raw_ocr_text='Synthetic answer', score=2, max_score=3))
            db.commit()
            with patch('services.grading_service._assessment_completion') as provider:
                with self.assertRaisesRegex(ScanOwnershipRequired, 'Verify page ownership'):
                    grade_answer('ans', db)
            provider.assert_not_called()
        approval = self.client.post('/api/answers/ans/resolve-review',
                                    json={'action':'approve', 'was_review_warranted':True})
        self.assertEqual(approval.status_code, 409)
        self.assertIn('Verify page ownership', approval.json()['detail'])

    def test_manual_marking_uses_original_template_evidence_and_preserves_ai_history(self):
        from services.grade_export_service import build_grade_export
        from services.rubric_version_service import require_guide_review

        with self.Session() as db:
            question = db.get(Question, 'q1')
            question.rubric_json = {'max_score':3, 'scoring_contract':'exact', 'criteria':[
                {'id':'result', 'title':'Result', 'description':'States the result.', 'points':2,
                 'scoring_type':'binary', 'partial_credit_allowed':False},
                {'id':'reason', 'title':'Reason', 'description':'Explains the inverse relationship.', 'points':1,
                 'scoring_type':'binary', 'partial_credit_allowed':False}]}
            db.commit()
        self.assertEqual(self.confirm(outline()).status_code, 200)
        scan = paper(4, ids=['001','001','002','002'])
        preview = self.saved_preview(scan)
        with patch.object(exams, 'dispatch_processing_job', side_effect=lambda job, db: job):
            accepted = self.accept_preview(preview, scan)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        with self.Session() as db:
            job = db.query(ProcessingJob).one()
            first, second = job.payload['submission_ids']
        manual = '/api/exams/exam/manual-marking'
        url = f'{manual}/q1/papers/{first}'
        self.assertEqual(len(self.client.get(manual).json()['papers']), 2)
        self.assertIn('active job', self.client.get(url).json()['blocker'])
        with self.Session() as db:
            db.query(ProcessingJob).one().status = 'completed'
            db.add(Answer(id='proposal', institution_id='school', question_id='q1', submission_id=first,
                          score=1, max_score=3, grading_raw_response={'grading_run_id':'original'}))
            db.add(GradingRun(id='original', answer_id='proposal', mode='image_text', model_name='synthetic',
                              prompt_version='frozen', ocr_text_snapshot='', rubric_snapshot={}, score=1,
                              max_score=3, feedback='', reasoning='', criteria_scores=[], needs_review=True,
                              llm_confidence=70, final_confidence=60, response_json={'original':1}))
            db.commit()
        before = self.client.get(url).json()
        self.assertFalse(before['blocker'], before)
        self.assertEqual([page['index'] for page in before['pages']], [0])
        self.assertEqual(self.client.put(url, json={'token':before['token'], 'marks':{'result':1,'reason':0}}).status_code, 422)
        valid = {'token':before['token'], 'marks':{'result':2,'reason':0}, 'notes':'The reason is missing.'}
        saved = self.client.put(url, json=valid)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['manual_mark']['score'], 2)
        self.assertEqual(self.client.put(url, json=valid).status_code, 409)
        blank_url = f'{manual}/q1/papers/{second}'
        unmarked = self.client.get(blank_url).json()
        self.assertIsNone(unmarked['recorded_score'])
        self.assertEqual(self.client.put(blank_url, json={'token':unmarked['token'], 'marks':{'result':0,'reason':0}}).status_code, 200)
        self.actor = 'stranger'
        self.assertEqual(self.client.get(url).status_code, 404)
        with self.Session() as db:
            original = db.query(GradingRun).one()
            self.assertEqual((original.score, original.response_json), (1, {'original':1}))
            self.assertEqual(db.get(Answer, 'proposal').score, 1)
            effective = {row['submission_id']: row['score'] for row in build_grade_export('exam','school',db).rows}
            self.assertEqual(effective, {first:2, second:0})
            require_guide_review(db.get(Question, 'q1'), db)
            db.commit()
            self.assertTrue(db.query(Answer).filter_by(submission_id=second).one().needs_review)

    def test_failed_confirmation_rolls_back_papers_and_leaves_preview_retryable(self):
        self.assertEqual(self.confirm(outline()).status_code, 200)
        scan = paper(4, ids=['001', '001', '002', '002'])
        url = self.saved_preview(scan)
        with patch('services.scan_intake_service.new_processing_job', side_effect=RuntimeError('Synthetic failure')):
            with self.assertRaisesRegex(RuntimeError, 'Synthetic failure'):
                self.accept_preview(url, scan)
        with self.Session() as db:
            self.assertIsNone(db.query(ScanIntake).one().job_id)
            self.assertEqual(db.query(Submission).count(), 0)
            self.assertEqual(db.query(Batch).count(), 0)
        self.assertFalse(list(self.uploads.glob('*.pdf')))
        with patch.object(exams, 'dispatch_processing_job', side_effect=lambda job, db: job):
            self.assertEqual(self.accept_preview(url, scan).status_code, 202)


    def test_manual_intake_requires_roster_and_never_starts_ocr(self):
        from services.scan_intake_service import grading_ownership_blocker

        self.assertEqual(self.confirm(outline()).status_code, 200)
        scan = paper(4, ids=['001', '001', '002', '002'])
        preview = self.saved_preview(scan)
        fields = {'page_ranges': '[[1,2],[3,4]]', 'ownership_confirmed': 'true', 'manual_marking': 'true'}

        def confirm():
            return self.client.post(f'{preview}/confirm', data=fields,
                                    files={'file': ('scan.pdf', scan, 'application/pdf')})

        self.assertEqual(confirm().status_code, 422)
        with self.Session() as db:
            for number in ('001', '002'):
                db.add(Student(id=number, institution_id='school', student_number=number, full_name=f'Student {number}'))
                db.add(CourseEnrollment(course_id='course', student_id=number))
            db.commit()
        with patch.object(exams, 'dispatch_processing_job') as dispatch:
            response = confirm()
            self.assertEqual(response.status_code, 202, response.text)
            accepted = response.json()
            self.assertEqual(confirm().json(), accepted)
            self.assertIsNone(accepted['job'])
            self.assertEqual(self.accept_preview(preview, scan).status_code, 409)
            dispatch.assert_not_called()
        with self.Session() as db:
            self.assertEqual(db.query(Batch).count(), 1)
            self.assertEqual(db.query(ProcessingJob).count(), 0)
            self.assertEqual(db.query(Submission).count(), 2)
            first = db.query(Submission).filter_by(student_id='001').one()
            first.student_id = '002'
            self.assertIsNotNone(grading_ownership_blocker(db, first))


if __name__ == '__main__':
    unittest.main()
