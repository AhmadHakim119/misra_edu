import unittest
from unittest.mock import patch, Mock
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

    def test_running_pause_waits_for_checkpoint_and_signals_worker(self):
        job=self._job(status='processing')
        with patch('services.job_queue_service.redis_connection') as redis:
            control_processing_job(job,self.db,'pause')
            redis.return_value.set.assert_called_once()
        self.assertEqual(job.status,'processing')
        self.assertEqual(job_to_dict(job)['status'],'pausing')

    def test_activity_controls_are_owner_scoped(self):
        job=self._job()
        with self.assertRaises(HTTPException) as error:control_activity(job.id,'pause',self.db,self.other_user)
        self.assertEqual(error.exception.status_code,404)

    def test_cancel_a_paused_activity(self):
        job=self._job()
        control_processing_job(job,self.db,'pause');self.db.commit()
        control_processing_job(job,self.db,'cancel');self.db.commit()
        self.assertEqual(job_to_dict(job)['status'],'cancelled')

    def test_running_setup_pauses_even_if_progress_overwrites_payload(self):
        from services.job_execution_service import execute_processing_job
        from services.grading_control import check_grading_active
        job=self._job(job_type='exam_setup',rq_job_id='rq-control',payload={'exam_id':self.exam.id})
        signals={}
        redis=Mock()
        redis.get.side_effect=lambda key:signals.get(key)
        redis.set.side_effect=lambda key,value:signals.update({key:value.encode()})
        rq=Mock(id='rq-control')
        def extraction(current,db,progress):
            with self.Session() as api:
                owned=api.get(type(job),job.id)
                control_processing_job(owned,api,'pause');api.commit()
            current.payload={'exam_id':self.exam.id,'pages':{'0:0':{'questions':[]}}}
            db.commit()
            check_grading_active()
            raise AssertionError('Paused work continued')
        with patch('services.job_execution_service.SessionLocal',self.Session),patch('services.job_execution_service.get_current_job',return_value=rq),patch('services.job_execution_service.redis_connection',return_value=redis),patch('services.job_queue_service.redis_connection',return_value=redis),patch('services.exam_setup_service.extract_setup_documents',side_effect=extraction):
            execute_processing_job(job.id)
        self.db.expire_all()
        saved=self.db.get(type(job),job.id)
        self.assertEqual(job_to_dict(saved)['status'],'paused')
        self.assertIn('pages',saved.payload)
