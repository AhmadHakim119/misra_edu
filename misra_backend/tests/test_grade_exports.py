import io
import os
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
from hashlib import sha256
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


os.environ.setdefault("GEMINI_API_KEY", "test-key-not-used")

from database import Base  # noqa: E402
import models  # noqa: E402,F401
from models import Answer, Course, Exam, Institution, Question, Student, Submission, User  # noqa: E402
from services.grade_export_service import (  # noqa: E402
    blackboard_omission_reasons,
    build_csv,
    build_grade_export,
    build_export_preflight,
    build_xlsx,
)


class GradeExportTests(unittest.TestCase):
    def test_metadata_and_csv_header_cannot_be_spreadsheet_formulas(self):
        export = build_grade_export('exam-1', 'institution-1', self.db)
        export.exam.title = '=1+1'
        export.course.title = '@SUM(1,1)'
        export.course.course_code = '+1+1'
        export.course.term = '-1+1'
        content, _ = build_csv(export, 'blackboard', 'student_number')
        self.assertIn("'=1+1", content.decode('utf-8-sig'))
        workbook = load_workbook(io.BytesIO(build_xlsx(export)), data_only=False)
        for row in workbook['Export notes'].iter_rows(min_row=2):
            self.assertNotEqual(row[1].data_type, 'f')

    def setUp(self):
        engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        institution = Institution(id="institution-1", name="Test University")
        teacher = User(
            id="teacher-1",
            institution_id=institution.id,
            email="teacher@example.edu",
            hashed_password="not-used",
            role="teacher",
        )
        course = Course(
            id="course-1",
            institution_id=institution.id,
            teacher_id=teacher.id,
            course_code="CS2071",
            title="Database Systems",
        )
        exam = Exam(
            id="exam-1",
            institution_id=institution.id,
            course_id=course.id,
            title="Midterm",
            language="en",
        )
        question = Question(
            id="question-1",
            institution_id=institution.id,
            exam_id=exam.id,
            question_number="1",
            question_text="Create an EER diagram.",
            max_score=10,
            rubric_json={},
            order_index=1,
            language="en",
        )
        student = Student(
            id="student-1",
            institution_id=institution.id,
            student_number="S1001",
            full_name="Student One",
            email="student@example.edu",
        )
        submission = Submission(
            id="submission-1",
            institution_id=institution.id,
            exam_id=exam.id,
            student_id=student.id,
            original_file_path="unused.pdf",
            status="reviewed",
        )
        answer = Answer(
            id="answer-1",
            institution_id=institution.id,
            submission_id=submission.id,
            question_id=question.id,
            score=8,
            max_score=10,
            needs_review=False,
            review_status="approved",
        )
        self.db.add_all([institution, teacher, course, exam, question, student, submission, answer])
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_blackboard_profile_contains_ready_grade(self):
        export = build_grade_export("exam-1", "institution-1", self.db)
        content, omitted = build_csv(export, "blackboard", "student_number")
        text = content.decode("utf-8-sig")

        self.assertEqual(omitted, 0)
        self.assertIn("Username", text)
        self.assertIn("S1001", text)
        self.assertIn(",8", text)

    def test_xlsx_has_gradebook_and_question_breakdown(self):
        export = build_grade_export("exam-1", "institution-1", self.db)
        workbook = load_workbook(io.BytesIO(build_xlsx(export)), data_only=False)

        self.assertEqual(workbook.sheetnames, ["Gradebook", "Question breakdown", "Export notes"])
        self.assertEqual(workbook["Gradebook"]["A2"].value, "S1001")
        self.assertEqual(workbook["Gradebook"]["D2"].value, 8)
        self.assertEqual(workbook["Question breakdown"]["C2"].value, "1")

    def test_cross_institution_export_is_rejected(self):
        with self.assertRaises(ValueError):
            build_grade_export("exam-1", "different-institution", self.db)

    def test_blackboard_omission_explains_missing_identifier(self):
        submission = self.db.query(Submission).filter(Submission.id == "submission-1").one()
        submission.student_id = None
        submission.extracted_student_name = "Student One"
        self.db.commit()

        export = build_grade_export("exam-1", "institution-1", self.db)
        _, omitted = build_csv(export, "blackboard", "student_number")
        reasons = blackboard_omission_reasons(export, "student_number")

        self.assertEqual(omitted, 1)
        self.assertEqual(reasons["missing_identifier"], 1)
        self.assertEqual(reasons["incomplete_grading"], 0)

    def test_blackboard_preflight_keeps_identity_context_out_of_import_columns(self):
        export = build_grade_export("exam-1", "institution-1", self.db)
        preflight = build_export_preflight(export, "student_number")

        self.assertEqual(preflight["counts"]["ready"], 1)
        self.assertEqual(preflight["rows"][0]["student_name"], "Student One")
        self.assertEqual(preflight["rows"][0]["username"], "S1001")
        self.assertEqual(preflight["rows"][0]["issues"], [])

    def test_release_requires_an_instructor_and_retries_preserve_frozen_csv(self):
        from fastapi import HTTPException
        from models import GradeRelease
        from routers.exports import create_grade_release, download_grade_release

        actor = self.db.get(User, 'teacher-1')
        paper = self.db.get(Submission, 'submission-1')
        paper.identity_status = 'matched'
        self.db.commit()
        guide = {'errors': [], 'pending_count': 0, 'review_token': 'frozen-guide', 'questions': [
            {'question_id': 'question-1', 'question_number': '1', 'rubric': {'max_score': 10},
             'rubric_status': 'approved', 'needs_rubric_draft': False, 'rubric_version_id': 'r1'}]}
        key = uuid4()
        with patch('services.grade_release_service.review_guide', return_value=guide):
            with self.assertRaises(HTTPException) as initial:
                create_grade_release('exam-1', key, 'student_number', self.db, actor)
            self.assertEqual(initial.exception.status_code, 409)
            answer = self.db.get(Answer, 'answer-1')
            answer.reviewed_by = actor.id
            self.db.commit()
            first = create_grade_release('exam-1', key, 'student_number', self.db, actor)
        original = download_grade_release('exam-1', key, self.db, actor).body
        answer.teacher_override_score = 3
        self.db.commit()
        self.assertEqual(create_grade_release('exam-1', key, 'student_number', self.db, actor), first)
        self.assertEqual(download_grade_release('exam-1', key, self.db, actor).body, original)
        saved = self.db.get(GradeRelease, ('exam-1', str(key))).snapshot
        self.assertEqual(saved['question_rows'][0]['score'], 8)
        self.assertEqual(saved['rubrics'][0]['rubric_version_id'], 'r1')
        outsider = User(institution_id='different-institution')
        with self.assertRaises(HTTPException) as denied:
            download_grade_release('exam-1', key, self.db, outsider)
        self.assertEqual(denied.exception.status_code, 404)

    def test_marked_pdf_release_rolls_back_on_missing_original_and_scopes_download(self):
        from fastapi import HTTPException
        from PIL import Image
        from pypdf import PdfReader
        from models import GradeRelease, GradeReleasePdfChunk
        from routers.exports import create_grade_release, download_released_marked_pdf

        actor = self.db.get(User, 'teacher-1')
        paper = self.db.get(Submission, 'submission-1')
        paper.identity_status = 'matched'
        self.db.get(Answer, 'answer-1').reviewed_by = actor.id
        guide = {'errors': [], 'pending_count': 0, 'review_token': 'frozen-guide', 'questions': [
            {'question_id': 'question-1', 'question_number': '1', 'rubric': {'max_score': 10},
             'rubric_status': 'approved', 'needs_rubric_draft': False, 'rubric_version_id': 'r1'}]}
        key = uuid4()
        with tempfile.TemporaryDirectory() as directory, patch(
            'services.grade_release_service.review_guide', return_value=guide,
        ):
            source = Path(directory) / 'original.png'
            paper.original_file_path = str(source)
            self.db.commit()
            with self.assertRaises(HTTPException) as failed:
                create_grade_release('exam-1', key, 'student_number', self.db, actor, include_marked_pdfs=True)
            self.assertEqual(failed.exception.status_code, 409)
            self.assertIsNone(self.db.get(GradeRelease, ('exam-1', str(key))))
            self.assertEqual(self.db.query(GradeReleasePdfChunk).count(), 0)

            with Image.new('RGB', (40, 60), 'white') as original:
                original.save(source)
            created = create_grade_release('exam-1', key, 'student_number', self.db, actor, include_marked_pdfs=True)
            self.assertEqual(created['marked_papers'][0]['paper_id'], paper.id)
            source.unlink()
            response = download_released_marked_pdf('exam-1', key, paper.id, self.db, actor)
            pdf = PdfReader(io.BytesIO(response.body))
            self.assertEqual(len(pdf.pages), 2)
            self.assertIn('Question 1   8 / 10', pdf.pages[0].extract_text())
            self.assertEqual(response.headers['cache-control'], 'private, no-store')

            outsider = User(institution_id='different-institution')
            for owner, paper_id in ((outsider, paper.id), (actor, 'different-paper')):
                with self.assertRaises(HTTPException) as denied:
                    download_released_marked_pdf('exam-1', key, paper_id, self.db, owner)
                self.assertEqual(denied.exception.status_code, 404)

    def test_marked_pdf_keeps_visible_markup_without_active_links(self):
        from pypdf import PdfReader, PdfWriter
        from pypdf.annotations import FreeText, Link
        from pypdf.generic import DictionaryObject, NameObject
        from services.marked_pdf_service import build_marked_pdf

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'annotated.pdf'
            writer = PdfWriter()
            writer.add_blank_page(100, 100)
            note = FreeText(text='Handwritten correction', rect=(10, 10, 80, 40))
            note[NameObject('/A')] = DictionaryObject({NameObject('/S'): NameObject('/Launch')})
            writer.add_annotation(0, note)
            writer.add_annotation(0, Link(rect=(10, 60, 80, 80), url='https://example.test'))
            writer.write(source)
            submission = self.db.get(Submission, 'submission-1')
            submission.original_file_path = str(source)
            content = build_marked_pdf(submission, {'student_number': 'S1', 'score': 0, 'max_score': 1},
                                       [], release_id='test', title='Synthetic', rubrics={}, paper_only=True)

        pdf = PdfReader(io.BytesIO(content))
        self.assertIn('Paper component only', pdf.pages[0].extract_text())
        annotation, = pdf.pages[1]['/Annots']
        self.assertEqual(annotation.get_object()['/Subtype'], '/FreeText')
        self.assertNotIn('/A', annotation.get_object())

    def test_blackboard_omits_both_duplicate_usernames_and_keeps_distinct_rows(self):
        self.db.add_all([
            Student(id="another-student", institution_id="institution-1", student_number="S1002",
                    full_name="Other Student", email="other@example.edu"),
            Submission(id="duplicate-paper", institution_id="institution-1", exam_id="exam-1",
                       original_file_path="duplicate.pdf", extracted_student_number=" s1001 ", status="reviewed"),
            Submission(id="other-paper", institution_id="institution-1", exam_id="exam-1",
                       original_file_path="other.pdf", student_id="another-student", status="reviewed"),
            Answer(id="duplicate-mark", institution_id="institution-1", submission_id="duplicate-paper",
                   question_id="question-1", score=3, max_score=10, needs_review=False, review_status="approved"),
            Answer(id="other-mark", institution_id="institution-1", submission_id="other-paper",
                   question_id="question-1", score=9, max_score=10, needs_review=False, review_status="approved"),
        ])
        self.db.commit()
        export = build_grade_export("exam-1", "institution-1", self.db)
        preflight = build_export_preflight(export, "student_number")
        self.assertEqual(preflight["counts"]["ready"], 1)
        self.assertEqual(preflight["counts"]["duplicate_identifier"], 2)
        held = {row["submission_id"]: row["score"] for row in preflight["rows"] if any(
            issue["code"] == "duplicate_identifier" and issue["blocking"] for issue in row["issues"])}
        self.assertEqual(held, {"submission-1": 8, "duplicate-paper": 3})
        csv, omitted = build_csv(export, "blackboard", "student_number")
        self.assertEqual(omitted, 2)
        self.assertEqual(blackboard_omission_reasons(export, "student_number")["duplicate_identifier"], 2)
        self.assertEqual(csv.decode("utf-8-sig").splitlines()[1:], ["S1002,9.0"])
        self.assertEqual(build_export_preflight(export, "email")["counts"]["duplicate_identifier"], 0)

    def test_blackboard_requires_the_saved_template_ownership_proof(self):
        from models import Batch, ExamTemplateVersion, ScanIntake, SubmissionTemplate

        with tempfile.TemporaryDirectory() as directory:
            original = b"Verified synthetic raster paper"
            path = Path(directory, "paper.pdf")
            path.write_bytes(original)
            submission = self.db.get(Submission, "submission-1")
            submission.original_file_path = str(path)
            submission.page_count = 2
            submission.batch_id = "batch"
            self.db.add_all([
                Batch(id="batch", institution_id="institution-1", exam_id="exam-1"),
                ExamTemplateVersion(id="template", exam_id="exam-1", version_number=1, manifest={}),
                SubmissionTemplate(submission_id=submission.id, template_id="template"),
                ScanIntake(template_id="template", scan_sha256="fixture", proposal={}, batch_id="batch",
                           confirmation={"paper_owners": {submission.id: {
                               "student_id": submission.student_id, "paper_sha256": sha256(original).hexdigest(),
                           }}}),
            ])
            self.db.commit()

            export = build_grade_export("exam-1", "institution-1", self.db)
            self.assertEqual(build_csv(export, "blackboard", "student_number")[1], 0)
            path.write_bytes(original + b"changed")
            export = build_grade_export("exam-1", "institution-1", self.db)
            check = build_export_preflight(export, "student_number")
            self.assertEqual(check["counts"]["ready"], 0)
            self.assertEqual(check["counts"]["ownership_unverified"], 1)
            self.assertEqual(check["rows"][0]["issues"][0]["code"], "ownership_unverified")
            self.assertEqual(blackboard_omission_reasons(export, "student_number")["ownership_unverified"], 1)
            self.assertEqual(build_csv(export, "blackboard", "student_number")[1], 1)
            self.assertEqual(check["rows"][0]["score"], 8)
            self.assertEqual(self.db.get(Answer, "answer-1").score, 8)


if __name__ == "__main__":
    unittest.main()
