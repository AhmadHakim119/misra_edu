import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("DB_URL", "sqlite://")

from database import Base, get_db
from models import Answer, AnswerSource, Batch, Course, Exam, Institution, ProcessingJob, Question, Submission, User
from routers.results import router
from services.auth_dependencies import require_instructor
from services.inference_profiles import local_profile, profile_scope
from services.job_execution_service import execute_processing_job
from services.template_review_service import TemplateReviewRequired


class NativeTemplateReviewTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.addCleanup(engine.dispose)
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.paper = Path(self.folder.name) / "synthetic.pdf"
        self.paper.write_bytes(b"%PDF-synthetic-only")
        with self.Session() as db:
            db.add_all([
                Institution(id="school", name="Synthetic school"), Institution(id="other", name="Other school"),
                User(id="teacher", institution_id="school", email="teacher@example.test", hashed_password="unused", role="teacher"),
                User(id="other-teacher", institution_id="other", email="other@example.test", hashed_password="unused", role="teacher"),
                Course(id="course", institution_id="school", teacher_id="teacher", course_code="SYN", title="Synthetic"),
                Exam(id="exam", institution_id="school", course_id="course", title="Synthetic exam", language="en"),
                Batch(id="batch", institution_id="school", exam_id="exam", total_count=1),
                Submission(id="paper", institution_id="school", exam_id="exam", batch_id="batch", page_count=3,
                           original_file_path=str(self.paper), status="uploaded"),
                Question(id="q1", institution_id="school", exam_id="exam", question_number="1",
                         question_text="Choose an option.", max_score=3, order_index=1, rubric_json={}),
                Question(id="q3", institution_id="school", exam_id="exam", question_number="3",
                         question_text="Show the working.", max_score=3, order_index=2, rubric_json={}),
            ])
            db.commit()
        app = FastAPI()
        app.include_router(router)
        self.user_id = "teacher"

        def session():
            with self.Session() as db:
                yield db

        def instructor():
            with self.Session() as db:
                return db.get(User, self.user_id)

        app.dependency_overrides[get_db] = session
        app.dependency_overrides[require_instructor] = instructor
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.path = "/api/submissions/paper"

    def stop_with_geometry(self, *, batch=False, retry=False):
        try:
            import cv2
            import numpy as np
            import scipy  # noqa: F401
        except ImportError as error:
            self.skipTest(f"Optional template geometry dependency missing: {error.name}")
        from schemas.exam_template import AlignmentSettings, TemplatePage
        from types import SimpleNamespace

        def form(seed):
            image = np.full((800, 600, 3), 255, dtype=np.uint8)
            rng = np.random.default_rng(seed)
            for y in (70, 105, 145, 185, 225, 565, 605, 650, 700, 745):
                words = "".join(rng.choice(list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"), size=24))
                cv2.putText(image, words, (int(rng.integers(35, 90)), y), cv2.FONT_HERSHEY_SIMPLEX,
                            .7, (18, 18, 18), 2, cv2.LINE_AA)
            return image

        outer = {"x": .16, "y": .36, "width": .65, "height": .24}
        layouts = [
            TemplatePage.model_validate({"regions": [{"question_number": "1", "box": outer,
                "required_ink_boxes": [{"x": .24, "y": .42, "width": .08, "height": .05}]}]}),
            TemplatePage.model_validate({"regions": [{"question_number": "3", "box": outer}]}),
            TemplatePage(),
        ]
        template = SimpleNamespace(institution_id="school", exam_id="exam", pages=layouts,
            manifest_sha256="a" * 64, settings=AlignmentSettings(min_inliers=12, min_inlier_fraction=.35,
                min_inlier_margin=6, max_blank_fraction=.001, max_overflow_fraction=.0001))
        cv2.setRNGSeed(3151)
        blanks = [form(index) for index in (1, 2, 3)]
        scans = [image.copy() for image in blanks]
        cv2.circle(scans[0], (116, 369), 14, (0, 0, 0), 3)
        cv2.putText(scans[1], "continued", (160, 515), cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 0, 0), 3)
        scans[2][:] = 255
        with self.Session() as db:
            if retry:
                db.get(ProcessingJob, "job").status = "retrying"
            else:
                db.add(ProcessingJob(id="job", institution_id="school", requested_by="teacher",
                    submission_id=None if batch else "paper", batch_id="batch" if batch else None,
                    job_type="ocr_batch" if batch else "ocr_submission", status="queued", payload={}))
            db.commit()
        with (
            patch.dict(os.environ, {"MISRA_CONFIRMED_TEMPLATE_FILE": "synthetic.json"}),
            patch("services.job_execution_service.SessionLocal", self.Session),
            patch("services.template_alignment_service.read_template", return_value=(template, b"blank")),
            patch("services.template_alignment_service.render_pages", side_effect=[scans, blanks]),
            patch("services.ocr_service.extract_page") as provider,
            profile_scope(local_profile()),
        ):
            if batch:
                execute_processing_job("job")
            else:
                with self.assertRaises(TemplateReviewRequired):
                    execute_processing_job("job")
            provider.assert_not_called()
        return self.client.get(self.path + "/extraction-review").json()

    def test_blocked_worker_saves_geometry_and_owned_observations_without_grading(self):
        report = self.stop_with_geometry()
        self.assertFalse(report["readiness"]["bulk_grading_allowed"])
        review = report["template_review"]
        by_code = {row["code"]: row for row in review["findings"] if row.get("page_index") != 0
                   or row["code"] == "response_cell_unconfirmed"}
        self.assertIn("response_cell_unconfirmed", by_code, review["findings"])
        cell, overflow = by_code["response_cell_unconfirmed"], by_code["overflow_ink"]
        self.assertEqual((cell["page_index"], cell["question_number"], cell["cell"]), (0, "1", 1))
        self.assertAlmostEqual(cell["box"]["x"], .24, delta=.02)
        self.assertEqual(overflow["page_index"], 1)
        self.assertIn("low_or_ambiguous_alignment", by_code)
        body = {"attempt_id": review["attempt_id"], "version": 0, "finding_id": cell["id"],
                "observation": "circled_choice", "note": "Q1 choice B circled beside the cell."}
        self.user_id = "other-teacher"
        self.assertEqual(self.client.put(self.path + "/template-review", json=body).status_code, 404)
        self.user_id = "teacher"
        saved = self.client.put(self.path + "/template-review", json=body)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["version"], 1)
        self.assertEqual(self.client.put(self.path + "/template-review", json=body).json(), saved.json())
        continuation = dict(body, finding_id=overflow["id"], observation="continuation", note="Continues Q3.")
        self.assertEqual(self.client.put(self.path + "/template-review", json=continuation).status_code, 409)
        self.assertEqual(self.client.put(self.path + "/template-review", json=dict(continuation, version=1)).status_code, 200)
        reread = self.client.get(self.path + "/extraction-review").json()
        self.assertEqual(len(reread["template_review"]["decisions"]), 2)
        self.assertEqual(self.stop_with_geometry(retry=True)["template_review"], reread["template_review"])
        self.assertFalse(reread["readiness"]["bulk_grading_allowed"])
        with self.Session() as db:
            self.assertEqual(db.get(ProcessingJob, "job").status, "failed")
            self.assertEqual(db.query(Answer).count(), 0)
        self.assertEqual(self.paper.read_bytes(), b"%PDF-synthetic-only")

    def test_batch_finding_supports_existing_local_confirmed_page_recovery(self):
        report = self.stop_with_geometry(batch=True)
        self.assertTrue(report["template_review"]["findings"])
        target = {"question_numbers": ["3"]}
        path = self.path + "/pages/1/"
        with patch("services.inference_service.configuration", return_value={"provider": "openrouter"}):
            self.assertEqual(self.client.post(path + "reextract", json=target).status_code, 400)
        with (
            patch.dict(os.environ, {"RECOVERY_SIGNING_KEY": "isolated-test-key"}),
            patch("services.inference_service.configuration", return_value={"provider": "local"}),
            patch("services.page_recovery_service.load_submission_page_bytes", return_value=b"synthetic"),
            patch("services.page_recovery_service.extract_recovery_page") as provider,
        ):
            from services.page_recovery_service import RecoveryPageResult
            provider.return_value = RecoveryPageResult(segments=[{
                "question_number": "3", "text": "Continued solution", "language": "en", "legibility": "clear",
                "has_math": False, "bounding_box": {"x": .2, "y": .6, "width": .4, "height": .1},
            }])
            preview = self.client.post(path + "reextract", json=target)
            self.assertEqual(preview.status_code, 200, preview.text)
            body = {key: preview.json()[key] for key in ("question_numbers", "segments", "preview_signature")}
            saved = self.client.post(path + "confirm-reextract", json=body)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["recovery"]["created_source_count"], 1)
            replay = self.client.post(path + "confirm-reextract", json=body)
            self.assertEqual(replay.json()["recovery"]["created_source_count"], 0)
        self.assertFalse(self.client.get(self.path + "/extraction-review").json()["readiness"]["bulk_grading_allowed"])
        with self.Session() as db:
            self.assertEqual(db.query(AnswerSource).one().extracted_text, "Continued solution")
