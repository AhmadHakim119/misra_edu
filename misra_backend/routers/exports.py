from __future__ import annotations

from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import get_db
from models import Exam, GradeRelease, GradeReleasePdfChunk, User
from services.auth_dependencies import require_instructor
from services.audit_service import record_audit_event
from services.grade_release_service import release_snapshot, store_marked_pdfs
from services.grade_export_service import (
    blackboard_omission_reasons,
    build_csv,
    build_export_preflight,
    build_grade_export,
    build_xlsx,
    safe_filename,
)


router = APIRouter(prefix="/api", tags=["exports"])


def _release_exam(db, exam_id, user, *, lock=False):
    query = select(Exam).where(Exam.id == exam_id, Exam.institution_id == user.institution_id)
    exam = db.scalar(query.with_for_update() if lock else query)
    if exam is None:
        raise HTTPException(404, 'Assessment not found.')
    if not inspect(db.connection()).has_table(GradeRelease.__tablename__):
        raise HTTPException(503, 'Install the grade release database upgrade.')
    return exam


def _release_metadata(release, *, identifier=None, include_marked_pdfs=None):
    if identifier is not None and release.snapshot['identifier'] != identifier:
        raise HTTPException(409, 'This release already uses a different Blackboard identifier.')
    marked_papers = release.snapshot.get('marked_papers', [])
    if include_marked_pdfs is not None and bool(marked_papers) != include_marked_pdfs:
        raise HTTPException(409, 'This release already uses a different file format selection.')
    return {'id': release.id, 'created_at': release.created_at, 'actor_id': release.actor_id,
            'identifier': release.snapshot['identifier'], 'paper_count': len(release.snapshot['rows']),
            'marked_papers': [{key: paper[key] for key in ('paper_id', 'student_name', 'student_number')}
                             for paper in marked_papers]}


@router.put('/exams/{exam_id}/releases/{release_id}')
def create_grade_release(exam_id: str, release_id: UUID,
                         identifier: str = Query(default='student_number', pattern='^(student_number|email)$'),
                         db: Session = Depends(get_db), user: User = Depends(require_instructor),
                         include_marked_pdfs: bool | None = None):
    exam = _release_exam(db, exam_id, user, lock=True)
    key = str(release_id)
    existing = db.get(GradeRelease, (exam.id, key))
    if existing:
        return _release_metadata(existing, identifier=identifier, include_marked_pdfs=include_marked_pdfs)
    if include_marked_pdfs and not inspect(db.connection()).has_table(GradeReleasePdfChunk.__tablename__):
        raise HTTPException(503, 'Install the marked PDF database upgrade.')
    try:
        snapshot = release_snapshot(db, exam, identifier)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    release = GradeRelease(exam_id=exam.id, id=key, actor_id=user.id, snapshot=snapshot)
    db.add(release)
    record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
                       action='grades_released', entity_type='exam', entity_id=exam.id,
                       details={'release_id': key, 'paper_count': len(snapshot['rows'])})
    try:
        if include_marked_pdfs:
            db.flush()
            store_marked_pdfs(db, release)
        db.commit()
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, str(error)) from error
    except IntegrityError:
        db.rollback()
        existing = db.get(GradeRelease, (exam_id, key))
        if existing is None:
            raise
        return _release_metadata(existing, identifier=identifier, include_marked_pdfs=include_marked_pdfs)
    return _release_metadata(release)


@router.get('/exams/{exam_id}/releases')
def list_grade_releases(exam_id: str, db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    _release_exam(db, exam_id, user)
    releases = db.scalars(select(GradeRelease).where(GradeRelease.exam_id == exam_id)
                          .order_by(GradeRelease.created_at.desc(), GradeRelease.id))
    return [_release_metadata(release) for release in releases]


@router.get('/exams/{exam_id}/releases/{release_id}/grades.csv')
def download_grade_release(exam_id: str, release_id: UUID, db: Session = Depends(get_db),
                           user: User = Depends(require_instructor)):
    _release_exam(db, exam_id, user)
    release = db.get(GradeRelease, (exam_id, str(release_id)))
    if release is None:
        raise HTTPException(404, 'Grade release not found.')
    return Response(content=release.snapshot['csv'].encode('utf-8'), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{release.snapshot["filename"]}"',
                             'Cache-Control': 'private, no-store'})


@router.get('/exams/{exam_id}/releases/{release_id}/papers/{paper_id}.pdf')
def download_released_marked_pdf(exam_id: str, release_id: UUID, paper_id: str, db: Session = Depends(get_db),
                                 user: User = Depends(require_instructor)):
    _release_exam(db, exam_id, user)
    release = db.get(GradeRelease, (exam_id, str(release_id)))
    paper = next((item for item in release.snapshot.get('marked_papers', []) if item['paper_id'] == paper_id), None) if release else None
    if paper is None:
        raise HTTPException(404, 'No marked PDF was saved for this paper in this release.')
    if not inspect(db.connection()).has_table(GradeReleasePdfChunk.__tablename__):
        raise HTTPException(503, 'Marked PDF storage is unavailable.')
    chunks = db.scalars(select(GradeReleasePdfChunk.content).where(
        GradeReleasePdfChunk.exam_id == exam_id, GradeReleasePdfChunk.release_id == str(release_id),
        GradeReleasePdfChunk.paper_id == paper_id,
    ).order_by(GradeReleasePdfChunk.position))
    content = b''.join(chunks)
    if sha256(content).hexdigest() != paper['sha256']:
        raise HTTPException(503, 'The saved marked PDF is unavailable or damaged.')
    filename = f"{safe_filename(paper['student_number'] or paper_id)}-marked.pdf"
    return Response(content=content, media_type='application/pdf',
                    headers={'Content-Disposition': f'attachment; filename="{filename}"',
                             'Cache-Control': 'private, no-store'})


@router.get("/exams/{exam_id}/exports/preflight")
def export_grades_preflight(
    exam_id: str,
    identifier: str = Query(default="student_number", pattern="^(student_number|email)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    try:
        export = build_grade_export(exam_id, user.institution_id, db)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return build_export_preflight(export, identifier)


@router.get("/exams/{exam_id}/exports/grades.csv")
def export_grades_csv(
    exam_id: str,
    profile: str = Query(default="generic", pattern="^(generic|blackboard)$"),
    identifier: str = Query(default="student_number", pattern="^(student_number|email)$"),
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    try:
        export = build_grade_export(exam_id, user.institution_id, db)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    content, omitted = build_csv(export, profile, identifier)
    reasons = blackboard_omission_reasons(export, identifier) if profile == "blackboard" else {}
    if profile == "blackboard" and omitted == len(export.rows) and export.rows:
        messages = []
        if reasons["missing_identifier"]:
            label = "email" if identifier == "email" else "student number / Blackboard username"
            messages.append(f"{reasons['missing_identifier']} missing {label}")
        if reasons["duplicate_identifier"]:
            messages.append(f"{reasons['duplicate_identifier']} share a Blackboard username with another paper")
        if reasons["incomplete_grading"]:
            messages.append(f"{reasons['incomplete_grading']} incompletely graded")
        if reasons["needs_review"]:
            messages.append(f"{reasons['needs_review']} awaiting review")
        if reasons["ownership_unverified"]:
            messages.append(f"{reasons['ownership_unverified']} awaiting page ownership verification")
        detail = "; ".join(messages) or "no rows are ready"
        raise HTTPException(
            status_code=409,
            detail=(
                f"No Blackboard rows can be exported yet: {detail}. "
                "Add the exact roster username/student number in the submission details, "
                "finish grading, verify page ownership, and resolve any flagged answers."
            ),
        )
    suffix = "blackboard" if profile == "blackboard" else "gradebook"
    filename = f"{safe_filename(export.exam.title)}-{suffix}.csv"
    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="grades_exported",
        entity_type="exam",
        entity_id=exam_id,
        details={"format": "csv", "profile": profile, "identifier": identifier, "row_count": len(export.rows) - omitted, "omitted_count": omitted},
    )
    db.commit()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-MISRA-Omitted-Rows": str(omitted),
            "X-MISRA-Missing-Identifier": str(reasons.get("missing_identifier", 0)),
            "X-MISRA-Duplicate-Identifier": str(reasons.get("duplicate_identifier", 0)),
            "X-MISRA-Incomplete-Grading": str(reasons.get("incomplete_grading", 0)),
            "X-MISRA-Needs-Review": str(reasons.get("needs_review", 0)),
            "X-MISRA-Unverified-Ownership": str(reasons.get("ownership_unverified", 0)),
        },
    )


@router.get("/exams/{exam_id}/exports/grades.xlsx")
def export_grades_xlsx(
    exam_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    try:
        export = build_grade_export(exam_id, user.institution_id, db)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    filename = f"{safe_filename(export.exam.title)}-gradebook.xlsx"
    content = build_xlsx(export)
    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="grades_exported",
        entity_type="exam",
        entity_id=exam_id,
        details={"format": "xlsx", "profile": "instructor_report", "row_count": len(export.rows)},
    )
    db.commit()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
