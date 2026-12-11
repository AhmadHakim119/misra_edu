from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from models import Answer, Course, Exam, Question, Student, Submission
from services.grading_scope_service import is_external_question, is_paper_question, scope_summary
from services.scan_intake_service import grading_ownership_blocker


FORMULA_PREFIXES = ("=", "+", "-", "@")


@dataclass(frozen=True)
class GradeExport:
    exam: Exam
    course: Course | None
    rows: list[dict]
    question_rows: list[dict]
    grading_scope: dict | None = None


def _safe_text(value: object | None) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


def _number(value: object | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _effective_score(answer: Answer | None) -> float | None:
    if not answer:
        return None
    return _number(answer.teacher_override_score if answer.teacher_override_score is not None else answer.score)


def build_grade_export(exam_id: str, institution_id: str, db: Session) -> GradeExport:
    exam = db.query(Exam).filter(Exam.id == exam_id, Exam.institution_id == institution_id).first()
    if not exam:
        raise ValueError("Assessment not found")

    course = db.query(Course).filter(Course.id == exam.course_id).first()
    questions = (
        db.query(Question)
        .filter(Question.exam_id == exam.id)
        .order_by(Question.order_index.asc(), Question.question_number.asc())
        .all()
    )
    grading_scope = scope_summary(questions)
    questions = [q for q in questions if is_paper_question(q)]
    paper_ids = {q.id for q in questions}
    submissions = (
        db.query(Submission)
        .filter(Submission.exam_id == exam.id)
        .order_by(Submission.uploaded_at.asc())
        .all()
    )
    submission_ids = [submission.id for submission in submissions]
    answers = (
        db.query(Answer).filter(Answer.submission_id.in_(submission_ids)).all()
        if submission_ids
        else []
    )
    answers_by_submission: dict[str, dict[str, Answer]] = defaultdict(dict)
    for answer in answers:
        answers_by_submission[answer.submission_id][answer.question_id] = answer

    student_ids = [submission.student_id for submission in submissions if submission.student_id]
    students = db.query(Student).filter(Student.id.in_(student_ids)).all() if student_ids else []
    students_by_id = {student.id: student for student in students}
    total_max = sum(float(question.max_score) for question in questions)

    rows: list[dict] = []
    question_rows: list[dict] = []
    for submission in submissions:
        student = students_by_id.get(submission.student_id)
        submission_answers = answers_by_submission.get(submission.id, {})
        scores = [_effective_score(submission_answers.get(question.id)) for question in questions]
        graded_count = sum(score is not None for score in scores)
        complete = bool(questions) and graded_count == len(questions)
        needs_review = any(
            answer.needs_review or answer.review_status == "pending"
            for answer in submission_answers.values() if answer.question_id in paper_ids
        )
        score = float(sum(Decimal(str(score)) for score in scores)) if complete else None
        student_number = student.student_number if student else submission.extracted_student_number
        student_name = student.full_name if student else submission.extracted_student_name
        email = student.email if student else None
        ownership_blocker = grading_ownership_blocker(db, submission)
        rows.append(
            {
                "submission_id": submission.id,
                "student_number": student_number,
                "student_name": student_name,
                "email": email,
                "score": score,
                "max_score": total_max,
                "percentage": (score / total_max * 100) if score is not None and total_max else None,
                "graded_questions": graded_count,
                "question_count": len(questions),
                "needs_review": needs_review,
                "ownership_blocker": ownership_blocker,
                "ready_for_lms": complete and not needs_review and not ownership_blocker,
                "submission_status": submission.status,
            }
        )
        for question, question_score in zip(questions, scores):
            answer = submission_answers.get(question.id)
            question_rows.append(
                {
                    "submission_id": submission.id,
                    "student_number": student_number,
                    "student_name": student_name,
                    "question_number": question.question_number,
                    "score": question_score,
                    "max_score": float(question.max_score),
                    "review_status": answer.review_status if answer else "not_graded",
                }
            )

    return GradeExport(exam=exam, course=course, rows=rows, question_rows=question_rows, grading_scope=grading_scope)


def _grade_column_title(export: GradeExport) -> str:
    title = export.exam.title.strip()
    if (export.grading_scope or {}).get("kind") == "paper_only":
        title += " — Paper component only"
    return f"{title} [Total Pts: {sum(row['max_score'] for row in export.rows[:1]):g}]"


def build_csv(export: GradeExport, profile: str, identifier: str) -> tuple[bytes, int]:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    omitted = 0
    if profile == "blackboard":
        writer.writerow(["Username", _safe_text(_grade_column_title(export))])
        for row in build_export_preflight(export, identifier)["rows"]:
            if not row["ready"]:
                omitted += 1
                continue
            writer.writerow([_safe_text(row["username"]), row["score"]])
    else:
        writer.writerow(
            [
                "Student ID",
                "Student Name",
                "Email",
                "Score",
                "Max Score",
                "Percentage",
                "Ready for LMS",
                "Review Status",
                "Submission ID",
                "Grading Scope",
            ]
        )
        for row in export.rows:
            writer.writerow(
                [
                    _safe_text(row["student_number"]),
                    _safe_text(row["student_name"]),
                    _safe_text(row["email"]),
                    row["score"] if row["score"] is not None else "",
                    row["max_score"],
                    row["percentage"] if row["percentage"] is not None else "",
                    "Yes" if row["ready_for_lms"] else "No",
                    "Needs review" if row["needs_review"] else "Clear",
                    row["submission_id"],
                    (export.grading_scope or {}).get("kind", "full_assessment"),
                ]
            )
    return ("\ufeff" + buffer.getvalue()).encode("utf-8"), omitted


def blackboard_omission_reasons(export: GradeExport, identifier: str) -> dict[str, int]:
    """Report the same blockers used by Blackboard CSV generation."""
    return {key: count for key, count in build_export_preflight(export, identifier)["counts"].items()
            if key not in {"ready", "missing_name"}}


def build_export_preflight(export: GradeExport, identifier: str) -> dict:
    rows = []
    counts = {
        "ready": 0,
        "missing_name": 0,
        "missing_identifier": 0,
        "duplicate_identifier": 0,
        "incomplete_grading": 0,
        "needs_review": 0,
        "ownership_unverified": 0,
    }
    field = "email" if identifier == "email" else "student_number"
    identifiers = [(row[field] or "").strip().casefold() for row in export.rows]
    occurrences = Counter(value for value in identifiers if value)
    for row, normalized_username in zip(export.rows, identifiers, strict=True):
        issues = []
        if not row["student_name"]:
            issues.append({"code": "missing_name", "message": "Student name is missing", "blocking": False})
            counts["missing_name"] += 1
        if not normalized_username:
            label = "Blackboard email" if identifier == "email" else "Blackboard username / student number"
            issues.append({"code": "missing_identifier", "message": f"{label} is missing", "blocking": True})
            counts["missing_identifier"] += 1
        elif occurrences[normalized_username] > 1:
            issues.append({"code": "duplicate_identifier", "message": "Multiple papers use this Blackboard username. Check the roster match.", "blocking": True})
            counts["duplicate_identifier"] += 1
        if not row["question_count"] or row["graded_questions"] != row["question_count"]:
            issues.append({"code": "incomplete_grading", "message": "Grading is incomplete", "blocking": True})
            counts["incomplete_grading"] += 1
        if row["needs_review"]:
            issues.append({"code": "needs_review", "message": "Instructor review is pending", "blocking": True})
            counts["needs_review"] += 1
        if row["ownership_blocker"]:
            issues.append({"code": "ownership_unverified", "message": row["ownership_blocker"], "blocking": True})
            counts["ownership_unverified"] += 1
        ready = not any(issue["blocking"] for issue in issues)
        if ready:
            counts["ready"] += 1
        rows.append(
            {
                "submission_id": row["submission_id"],
                "student_name": row["student_name"],
                "username": row[field],
                "score": row["score"],
                "max_score": row["max_score"],
                "ready": ready,
                "issues": issues,
            }
        )
    return {
        "assessment": export.exam.title,
        "identifier": identifier,
        "grade_column": _grade_column_title(export),
        "grading_scope": export.grading_scope,
        "counts": counts,
        "rows": rows,
    }


def _style_sheet(sheet, widths: list[float]) -> None:
    header_fill = PatternFill("solid", fgColor="DDE9DF")
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="294536")
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width


def build_xlsx(export: GradeExport) -> bytes:
    workbook = Workbook()
    gradebook = workbook.active
    gradebook.title = "Gradebook"
    gradebook.append(
        [
            "Student ID",
            "Student Name",
            "Email",
            "Score",
            "Max Score",
            "Percentage",
            "Ready for LMS",
            "Review Status",
            "Submission ID",
            "Grading Scope",
        ]
    )
    for row in export.rows:
        gradebook.append(
            [
                _safe_text(row["student_number"]),
                _safe_text(row["student_name"]),
                _safe_text(row["email"]),
                row["score"],
                row["max_score"],
                row["percentage"] / 100 if row["percentage"] is not None else None,
                "Yes" if row["ready_for_lms"] else "No",
                "Needs review" if row["needs_review"] else "Clear",
                row["submission_id"],
                (export.grading_scope or {}).get("kind", "full_assessment"),
            ]
        )
    for cell in gradebook["F"][1:]:
        cell.number_format = "0.00%"
    _style_sheet(gradebook, [18, 26, 30, 12, 12, 14, 16, 16, 38, 24])

    breakdown = workbook.create_sheet("Question breakdown")
    breakdown.append(
        ["Student ID", "Student Name", "Question", "Score", "Max Score", "Review Status", "Submission ID"]
    )
    for row in export.question_rows:
        breakdown.append(
            [
                _safe_text(row["student_number"]),
                _safe_text(row["student_name"]),
                _safe_text(row["question_number"]),
                row["score"],
                row["max_score"],
                row["review_status"],
                row["submission_id"],
            ]
        )
    _style_sheet(breakdown, [18, 26, 14, 12, 12, 18, 38])

    metadata = workbook.create_sheet("Export notes")
    metadata.append(["Field", "Value"])
    metadata.append(["Assessment", _safe_text(export.exam.title)])
    if (export.grading_scope or {}).get("kind") == "paper_only":
        metadata.append(["Scope", "Paper component only; external practical marks are not included."])
        metadata.append(["Externally assessed questions", ", ".join(export.grading_scope["external_question_numbers"])])
    metadata.append(["Course", _safe_text(export.course.title if export.course else "")])
    metadata.append(["Course code", _safe_text(export.course.course_code if export.course else "")])
    metadata.append(["Term", _safe_text(export.course.term if export.course else "")])
    metadata.append(["Rule", "Teacher overrides are exported when present; unresolved or incomplete rows are not LMS-ready."])
    _style_sheet(metadata, [20, 90])
    metadata.column_dimensions["B"].width = 90
    for cell in metadata["B"]:
        cell.alignment = Alignment(wrap_text=True, vertical="top")

    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def safe_filename(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-.")
    return slug or "assessment"
