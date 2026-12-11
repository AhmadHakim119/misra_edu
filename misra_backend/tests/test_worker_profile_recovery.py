"""Worker routing and process-loss tests. SQLite and transport doubles only."""

from datetime import datetime, timedelta, timezone
import multiprocessing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests import test_job_queue as fixtures
from models import Answer, ProcessingJob, Question
from services.free_model_gateway import FreeCompletion
from services.inference_profiles import (
    FULL_LOCAL_PROFILE, LOCAL_PROFILE, VISION_PROFILE, VISION_MODEL, local_profile, profile_scope,
)
from services.inference_service import complete
from services.job_execution_service import UnsavedInferenceProfile, execute_processing_job
from services.job_queue_service import control_processing_job, job_to_dict, new_processing_job
from services.job_recovery_service import recover_orphaned_jobs


def _worker_process(db_url, job_id, saved):
    engine = create_engine(db_url)
    sessions = sessionmaker(bind=engine, autoflush=False)

    def fake_grading(job, db):
        db.get(Answer, 'saved-answer').score = 1
        db.commit()
        saved.set()
        # Hold inside an in-flight provider call until the parent terminates us.
        Event().wait(30)

    with patch('services.job_execution_service.SessionLocal', sessions), \
            patch('services.job_execution_service.get_current_job', return_value=Mock(id='first-delivery')), \
            patch('services.job_execution_service._grade_submission', side_effect=fake_grading):
        execute_processing_job(job_id)


def _recovery_process(db_url, outcome):
    engine = create_engine(db_url)
    with sessionmaker(bind=engine)() as db, patch('services.job_recovery_service.redis_connection'):
        result = recover_orphaned_jobs(db, now=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=2),
                                      stale_after_seconds=60,
                                      inspector=lambda *_: {'status': 'started',
                                                           'last_heartbeat': datetime.now(timezone.utc)})
        outcome.put((result['controls_settled'], result['requeued']))


class WorkerProfileRecoveryTests(unittest.TestCase):
    setUp = fixtures.ProcessingJobTests.setUp
    tearDown = fixtures.ProcessingJobTests.tearDown
    _job = fixtures.ProcessingJobTests._job

    def test_each_saved_profile_selects_its_own_transport(self):
        image = Image.new('RGB', (10, 10))
        response = FreeCompletion('{}', {})
        cases = (
            (FULL_LOCAL_PROFILE, 'local', 'local'),
            (LOCAL_PROFILE, 'gemini', 'local'),
            (VISION_PROFILE, 'gemini', 'local'),
            (None, 'openrouter', 'openrouter'),
        )
        for index, (selection, ocr, grading) in enumerate(cases):
            with self.subTest(profile=selection), patch.dict(os.environ, {
                'MISRA_AI_PROVIDER': 'openrouter', 'OCR_PROVIDER': 'openrouter', 'GRADING_PROVIDER': 'openrouter',
            }), profile_scope(local_profile(selection) if selection else None):
                job = new_processing_job(id=f'snapshot-{index}', status='queued',
                    institution_id=self.institution.id, submission_id=self.submission.id,
                    rq_job_id=f'delivery-{index}', job_type='grade_submission')
                self.db.add(job)
                self.db.commit()

            def fake_grade(*_):
                complete(['Read page', image], task='ocr')
                complete(['Grade answer', image] if selection == FULL_LOCAL_PROFILE else 'Grade answer')

            with patch.dict(os.environ, {'MISRA_AI_PROVIDER': 'gemini', 'OCR_PROVIDER': 'gemini',
                                         'GRADING_PROVIDER': 'gemini'}), \
                    patch('services.job_execution_service.SessionLocal', self.Session), \
                    patch('services.job_execution_service.get_current_job', return_value=Mock(id=f'delivery-{index}')), \
                    patch('services.job_execution_service._grade_submission', side_effect=fake_grade), \
                    patch('services.inference_service._ollama_completion', return_value=response) as local, \
                    patch('services.inference_service.gemini_generate', return_value='{}') as gemini, \
                    patch('services.inference_service.complete_openrouter', return_value=response) as router:
                execute_processing_job(job.id)
            for name, mock in (('local', local), ('gemini', gemini), ('openrouter', router)):
                self.assertEqual(mock.call_count, (ocr, grading).count(name))
            if selection == FULL_LOCAL_PROFILE:
                self.assertTrue(all(call.args[1] == VISION_MODEL for call in local.call_args_list))

    def test_missing_profile_cannot_send_student_work(self):
        job = self._job(job_type='grade_submission', rq_job_id='legacy-delivery', payload={})
        with patch('services.job_execution_service.SessionLocal', self.Session), \
                patch('services.job_execution_service.get_current_job', return_value=Mock(id='legacy-delivery')), \
                patch('services.job_execution_service._grade_submission') as provider:
            with self.assertRaisesRegex(UnsavedInferenceProfile, 'No AI setup is recorded'):
                execute_processing_job(job.id)
            provider.assert_not_called()
        self.db.refresh(job)
        self.assertEqual(job.status, 'failed')


class WorkerProcessRestartTests(unittest.TestCase):
    tearDown = fixtures.ProcessingJobTests.tearDown
    _job = fixtures.ProcessingJobTests._job

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.url = f"sqlite:///{Path(directory, 'restart.db').as_posix()}"
        with patch.object(fixtures, 'create_engine', side_effect=lambda *_a, **_kw: create_engine(self.url)):
            fixtures.ProcessingJobTests.setUp(self)

    def test_killed_during_pending_pause_recovers_without_losing_saved_grade(self):
        self.db.add(Question(id='restart-question', exam_id=self.exam.id, institution_id=self.institution.id,
                             question_number='1', order_index=1, rubric_json={}, max_score=1))
        self.db.add(Answer(id='saved-answer', question_id='restart-question', submission_id=self.submission.id,
                          institution_id=self.institution.id, raw_ocr_text='synthetic evidence'))
        self.db.commit()
        job = self._job(job_type='grade_submission', rq_job_id='first-delivery')
        job_id = job.id
        context = multiprocessing.get_context('spawn')
        saved = context.Event()
        worker = context.Process(target=_worker_process, args=(self.url, job_id, saved))
        worker.start()
        try:
            self.assertTrue(saved.wait(20), 'Test worker did not reach the provider checkpoint.')
            self.db.expire_all()
            control_processing_job(job, self.db, 'pause')
            self.db.commit()
            self.assertEqual(job_to_dict(job)['status'], 'pausing')
        finally:
            if worker.is_alive():
                worker.kill()
            worker.join(5)
        outcome = context.Queue()
        restarted = context.Process(target=_recovery_process, args=(self.url, outcome))
        restarted.start()
        restarted.join(20)
        try:
            self.assertEqual(restarted.exitcode, 0)
            self.assertEqual(outcome.get(timeout=2), (1, 0))
            self.db.expire_all()
            self.assertEqual(job_to_dict(job)['status'], 'paused')
            self.assertEqual(self.db.get(Answer, 'saved-answer').score, 1)
            self.assertEqual(self.db.query(ProcessingJob).count(), 1)
        finally:
            if restarted.is_alive():
                restarted.kill()
                restarted.join(5)
            outcome.close()
