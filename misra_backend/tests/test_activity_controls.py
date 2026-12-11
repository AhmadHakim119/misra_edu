import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
from fastapi import HTTPException
from tests import test_job_queue as queue_fixtures
from services.job_queue_service import control_processing_job, job_to_dict, retry_processing_job
from routers.jobs import control_activity

class ActivityControlTests(unittest.TestCase):
    setUp=queue_fixtures.ProcessingJobTests.setUp
    tearDown=queue_fixtures.ProcessingJobTests.tearDown
    _job=queue_fixtures.ProcessingJobTests._job

    def test_pause_queued_activity_and_resume_without_double_dispatch(self):
        job=self._job()
        control_processing_job(job,self.db,'pause');self.db.commit()
        self.assertEqual(job_to_dict(job)['status'],'paused')
        with patch('services.job_queue_service.redis_connection') as redis, patch('services.job_queue_service.dispatch_processing_job',side_effect=lambda j,db:j) as dispatch:
            resumed=control_processing_job(job,self.db,'resume')
            self.assertEqual(resumed.status,'retrying')
            self.assertNotIn('activity_control',resumed.payload)
            dispatch.assert_called_once()
            with self.assertRaises(ValueError):control_processing_job(job,self.db,'resume')

    def test_cancelled_activity_cannot_be_retried(self):
        job=self._job()
        control_processing_job(job,self.db,'cancel');self.db.commit()
        self.assertEqual(job_to_dict(job)['status'],'cancelled')
        with self.assertRaisesRegex(ValueError,'Cancelled'):retry_processing_job(job,self.db)

    def test_running_pause_is_durable_until_checkpoint(self):
        job=self._job(status='processing')
        with patch('services.job_queue_service.redis_connection') as redis:
            control_processing_job(job,self.db,'pause')
            redis.assert_not_called()
        self.assertEqual(job.status,'processing')
        self.assertEqual(job_to_dict(job)['status'],'pausing')

    def test_resume_cancels_pending_pause_without_creating_another_job(self):
        job=self._job(status='processing', rq_job_id='active-rq')
        with patch('services.job_queue_service.redis_connection') as redis:
            control_processing_job(job,self.db,'pause')
            resumed=control_processing_job(job,self.db,'resume')
        self.assertEqual(resumed.status,'processing')
        self.assertNotIn('activity_control',resumed.payload)
        self.assertEqual(job_to_dict(resumed)['status'],'processing')
        self.assertEqual(resumed.progress_message,'Pause cancelled; processing continues')
        redis.assert_not_called()

    def test_cancelled_pause_checkpoint_requeues_the_same_job(self):
        """A Keep-running click may clear Redis just after a checkpoint raised."""
        from services.grading_control import GradingStopped
        from services.job_execution_service import execute_processing_job
        job = self._job(status='queued', rq_job_id='rq-resume-race', job_type='grade_submission')
        rq = Mock(id='rq-resume-race')
        def crossed_checkpoint(item, db):
            with self.Session() as api:
                owned = api.get(type(item), item.id)
                control_processing_job(owned, api, 'pause')
                api.commit()
                control_processing_job(owned, api, 'resume')
                api.commit()
            raise GradingStopped()
        with patch('services.job_execution_service.SessionLocal', self.Session), \
                patch('services.job_execution_service.get_current_job', return_value=rq), \
                patch('services.job_queue_service.redis_connection'), \
                patch('services.job_execution_service._grade_submission', side_effect=crossed_checkpoint), \
                patch('services.job_execution_service.dispatch_processing_job', side_effect=lambda item, db: item) as dispatch:
            execute_processing_job(job.id)
        self.db.expire_all()
        saved = self.db.get(type(job), job.id)
        self.assertEqual(saved.status, 'retrying')
        self.assertEqual(saved.progress_message, 'Pause cancelled; resuming saved work')
        self.assertEqual(self.db.query(type(job)).count(), 1)
        dispatch.assert_called_once()

    def test_activity_controls_are_owner_scoped(self):
        job=self._job()
        with self.assertRaises(HTTPException) as error:control_activity(job.id,'pause',self.db,self.other_user)
        self.assertEqual(error.exception.status_code,404)

    def test_job_timestamp_falls_back_to_created_at(self):
        job=self._job()
        legacy=SimpleNamespace(**{field:getattr(job,field) for field in (
            'id','job_type','payload','status','progress_total','progress_current',
            'submission_id','batch_id','requested_by','progress_message','attempt_count',
            'max_attempts','error_message','created_at','started_at','completed_at')}, updated_at=None)
        self.assertEqual(job_to_dict(legacy)['updated_at'], job.created_at)

    def test_cancel_a_paused_activity(self):
        job=self._job()
        control_processing_job(job,self.db,'pause');self.db.commit()
        control_processing_job(job,self.db,'cancel');self.db.commit()
        self.assertEqual(job_to_dict(job)['status'],'cancelled')

    def test_running_setup_pauses_even_if_progress_overwrites_payload(self):
        from services.job_execution_service import execute_processing_job
        from services.grading_control import check_grading_active
        from services.inference_profiles import capture_job_profile
        job=self._job(job_type='exam_setup',rq_job_id='rq-control',
                      payload={'exam_id':self.exam.id, '_inference_profile':capture_job_profile()})
        rq=Mock(id='rq-control')
        def extraction(current,db,progress):
            with self.Session() as api:
                owned=api.get(type(job),job.id)
                control_processing_job(owned,api,'pause');api.commit()
            current.payload={**current.payload,'pages':{'0:0':{'questions':[]}}}
            progress(1, 2, 'Read page')
            raise AssertionError('Paused work continued')
        with patch('services.job_execution_service.SessionLocal',self.Session),patch('services.job_execution_service.get_current_job',return_value=rq),patch('services.exam_setup_service.extract_setup_documents',side_effect=extraction):
            execute_processing_job(job.id)
        self.db.expire_all()
        saved=self.db.get(type(job),job.id)
        self.assertEqual(job_to_dict(saved)['status'],'paused')
        self.assertNotIn('pages',saved.payload)
