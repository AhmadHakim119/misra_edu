from fastapi import APIRouter, Depends, HTTPException
from google.genai.errors import APIError as GeminiAPIError
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from database import get_db
from models import Exam, Question, RubricVersion, User
from schemas.rubric_input import (
    ExistingQuestionRubricSuggestionRequest,
    RubricVersionApprovalRequest,
    RubricVersionCreateRequest,
    RubricVersionUpdateRequest,
)
from services.inference_service import LocalInferenceError, LocalInferenceInputError
from services.rubric_service import RubricDraftError, suggest_rubric
from schemas.rubric_v2 import RubricPolicy, mark_hundredths
from services.auth_dependencies import require_instructor
from services.audit_service import record_audit_event
from services.rubric_version_service import (
    approve_rubric_version,
    create_rubric_version,
    get_effective_rubric,
    update_rubric_version,
)


router = APIRouter(prefix="/api", tags=["rubric-versions"])


class AssessmentGuideApprovalRequest(BaseModel):
    review_token: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm_reviewed: bool
    approve_selected_sources: bool = Field(default=False, strict=True)


def _guide_exam(db, exam_id, user):
    exam = db.query(Exam).filter(Exam.id == exam_id, Exam.institution_id == user.institution_id).first()
    if not exam:
        raise HTTPException(404, 'Assessment not found')
    return exam


@router.get('/exams/{exam_id}/marking-guide')
def review_assessment_guide(exam_id: str, db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    from services.assessment_guide_service import review_guide
    try:
        return review_guide(db, _guide_exam(db, exam_id, user))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.post('/exams/{exam_id}/marking-guide/approve')
def approve_assessment_guide(exam_id: str, payload: AssessmentGuideApprovalRequest,
    db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    from services.assessment_guide_service import approve_guide
    if not payload.confirm_reviewed:
        raise HTTPException(422, 'Confirm that you reviewed the whole guide before approval.')
    exam = _guide_exam(db, exam_id, user)
    try:
        changed = approve_guide(db, exam, user, payload.review_token,
            approve_selected_sources=payload.approve_selected_sources)
        record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
            action='assessment_guide_approved', entity_type='exam', entity_id=exam.id,
            details={'review_token':payload.review_token, 'approved_version_ids':changed})
        db.commit()
        return {'exam_id':exam.id, 'approved_version_ids':changed,
            'message':'Assessment guide approved. Existing grades and historical snapshots are unchanged.'}
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, str(error)) from error
    except Exception:
        db.rollback()
        raise


def _owned_question(db: Session, question_id: str, user: User) -> Question:
    question = (
        db.query(Question)
        .filter(
            Question.id == question_id,
            Question.institution_id == user.institution_id,
        )
        .first()
    )
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    return question


@router.post('/exams/{exam_id}/marking-guide/reopen')
def reopen_assessment_guide(exam_id: str, payload: AssessmentGuideApprovalRequest,
    db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    from services.assessment_guide_service import reopen_guide
    if not payload.confirm_reviewed:
        raise HTTPException(422, 'Confirm reopening the guide for corrections.')
    exam = _guide_exam(db, exam_id, user)
    try:
        changed = reopen_guide(db, exam, user, payload.review_token)
        record_audit_event(db, institution_id=user.institution_id, actor_id=user.id,
            action='assessment_guide_reopened', entity_type='exam', entity_id=exam.id,
            details={'review_token':payload.review_token, 'draft_version_ids':changed})
        db.commit()
        return {'exam_id':exam.id, 'draft_version_ids':changed,
            'message':'Guide reopened with saved correction drafts. New grading requires approval again. Previous results and versions remain in history.'}
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, str(error)) from error
    except Exception:
        db.rollback()
        raise


def _owned_rubric_version(
    db: Session,
    version_id: str,
    user: User,
) -> RubricVersion:
    version = (
        db.query(RubricVersion)
        .join(Question, Question.id == RubricVersion.question_id)
        .filter(
            RubricVersion.id == version_id,
            Question.institution_id == user.institution_id,
        )
        .first()
    )
    if not version:
        raise HTTPException(status_code=404, detail="Rubric version not found")
    return version


@router.post("/questions/{question_id}/suggest-rubric-version")
def suggest_existing_question_rubric_version(
    question_id: str,
    payload: ExistingQuestionRubricSuggestionRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    question = _owned_question(db, question_id, user)
    if not question.question_text or not question.question_text.strip():
        raise HTTPException(
            status_code=422,
            detail="Question text is required before AI can suggest a rubric",
        )

    exam = (
        db.query(Exam)
        .filter(
            Exam.id == question.exam_id,
            Exam.institution_id == user.institution_id,
        )
        .first()
    )
    if not exam:
        raise HTTPException(status_code=404, detail="Question exam not found")
    if payload.grading_approach == "custom" and payload.policy is None:
        raise HTTPException(
            status_code=422,
            detail="A custom grading approach requires an explicit policy",
        )

    draft = db.query(RubricVersion).filter(RubricVersion.question_id == question_id,
        RubricVersion.status == 'draft').order_by(RubricVersion.version_number.desc()).first()
    if draft:
        current_rubric = draft.rubric_json
    else:
        try:
            current_rubric, _ = get_effective_rubric(question, db)
        except ValueError:
            current_rubric = {}
    try:
        from services.assessment_guide_service import review_guide
        from services.answer_key_service import drafting_revision, drafting_version, public_version, rubric_reference_text
        from services.material_retrieval_service import retrieve_for_question, provider_sources
        from models import QuestionMaterialScopeVersion, AssessmentMaterialScopeVersion
        guide = review_guide(db, exam)
        guide_row = next((row for row in guide['questions'] if row['question_id'] == question.id), None)
        if guide_row is None:
            raise HTTPException(404, 'Question is unavailable for rubric drafting.')
        if payload.fill_pending_only and not guide_row['needs_rubric_draft']:
            raise HTTPException(409, 'This question already has a draft. Refresh the guide.')
        reference = guide_row['answer_key']
        key_selection = payload.preview_answer_key if payload.preview_only else None
        stale_key = {'code':'answer_key_changed',
                     'message':'The saved key changed. Reload the answer key before drafting again.'}
        if key_selection is not None and key_selection.revision != drafting_revision(reference):
            raise HTTPException(409, stale_key)
        preview = payload.preview_question if payload.preview_only else None
        if preview:
            try:
                mark_hundredths(preview.max_score)
            except ValueError:
                raise HTTPException(422, 'Enter question marks with at most two decimal places.') from None
        replacement=bool(payload.repair_instructions and payload.repair_mode=='replace')
        answer_text = (None if payload.fill_pending_only else payload.answer_key) or reference['reference_text'] or ''
        alternatives = '\n'.join(reference.get('acceptable_answers') or [])[:4000]
        try:
            pages = rubric_reference_text(question, reference, db) if reference.get('document_refs') and not replacement else ''
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        scope_data = None if replacement else guide_row['sources']
        context = None
        if scope_data and scope_data['mode'] != 'disabled':
            model = QuestionMaterialScopeVersion if guide_row['source_exception'] and guide_row['source_exception']['mode'] != 'inherit' else AssessmentMaterialScopeVersion
            context = provider_sources(retrieve_for_question(db, question, current_rubric,
                proposal_scope=db.get(model, scope_data['id'])))[0]
        from services.account_settings_service import profile_context
        instructor_profile = profile_context(db, user)
        saved_policy = current_rubric.get('policy') if payload.fill_pending_only else None
        rubric = suggest_rubric(
            question_text=preview.text if preview else guide_row['question_text'],
            subject=exam.title,
            max_score=preview.max_score if preview else guide_row['max_score'],
            language=preview.language if preview else guide_row['language'],
            answer_key=answer_text + ('\nAcceptable alternatives:\n' + alternatives if alternatives else ''),
            course_level=payload.course_level,
            expected_method=payload.expected_method,
            instructor_notes=payload.instructor_notes,
            repair_instructions=payload.repair_instructions,
            repair_mode=payload.repair_mode,
            grading_approach=(saved_policy or {}).get('grading_approach', payload.grading_approach),
            policy=RubricPolicy.model_validate(saved_policy) if saved_policy else
                (None if payload.fill_pending_only else payload.policy),
            current_rubric=current_rubric,
            course_sources=context,
            instructor_context=instructor_profile,
            exact_scoring=payload.exact_scoring or payload.preview_only or payload.fill_pending_only or bool(current_rubric.get("scoring_contract")),
            criterion_cues=[cue.model_dump() for cue in payload.criterion_cues],
            reference_pages=pages,
        )
    except RubricDraftError as error:
        detail=dict(message=str(error),**error.diagnostics) if error.diagnostics else str(error)
        raise HTTPException(502,detail) from None
    except (LocalInferenceError, LocalInferenceInputError) as error:
        raise HTTPException(502,str(error)) from None
    except (GeminiAPIError, RuntimeError, OSError, ValueError):
        raise HTTPException(502, 'AI drafting is temporarily unavailable. Check the selected setup and retry.') from None

    document = rubric.model_dump()
    if payload.preview_only:
        qid = question.id
        if key_selection is not None:
            db.rollback()
            key = drafting_version(qid, db)
            current_revision = public_version(key)['drafting_revision'] if key else None
            if current_revision != key_selection.revision:
                raise HTTPException(409, stale_key)
        return {'question_id': qid, 'rubric': document}
    try:
        exam_id, institution_id, qid = exam.id, user.institution_id, question.id
        db.rollback()
        exam = db.query(Exam).filter_by(id=exam_id, institution_id=institution_id).with_for_update().one_or_none()
        question = db.query(Question).filter_by(id=qid, exam_id=exam_id, institution_id=institution_id).with_for_update().one_or_none()
        if not exam or not question or review_guide(db, exam)['review_token'] != guide['review_token']:
            raise HTTPException(409, 'The question or answer key changed during drafting. Refresh and try again.')
        if current_rubric.get('question_definition'):
            document['question_definition'] = current_rubric['question_definition']
        version = create_rubric_version(
            question=question,
            rubric_json=document,
            source="ai",
            change_summary=(
                (payload.change_summary or "AI-generated Rubric V2 draft for instructor review.")
                + (f" Instructor profile v{instructor_profile['version_number']} ({instructor_profile['profile_id']}, SHA256 {instructor_profile['sha256']})."
                    if instructor_profile else "")
            ),
            db=db,
            created_by=user.id,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    return {
        "rubric_version": version,
        "active_rubric_version_id": question.active_rubric_version_id,
        "message": (
            "AI rubric draft created. Review or edit it, then approve it explicitly "
            "to make it active."
        ),
    }


@router.post("/questions/{question_id}/rubric-preview")
def preview_question_rubric(question_id: str, payload: ExistingQuestionRubricSuggestionRequest,
                            db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    request = payload.model_copy(update={"preview_only": True, "fill_pending_only": False})
    return suggest_existing_question_rubric_version(question_id, request, db, user)


@router.post("/questions/{question_id}/draft-missing-rubric")
def draft_missing_question_rubric(question_id: str,
                                  db: Session = Depends(get_db), user: User = Depends(require_instructor)):
    request = ExistingQuestionRubricSuggestionRequest(fill_pending_only=True)
    return suggest_existing_question_rubric_version(question_id, request, db, user)


@router.get("/questions/{question_id}/rubric")
def get_active_rubric(
    question_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    question = _owned_question(db, question_id, user)

    try:
        rubric, version_id = get_effective_rubric(question, db)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {
        "question_id": question.id,
        "rubric_version_id": version_id,
        "is_legacy_fallback": version_id is None,
        "rubric": rubric,
    }


@router.get("/questions/{question_id}/rubric-versions")
def list_rubric_versions(
    question_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    question = _owned_question(db, question_id, user)

    return (
        db.query(RubricVersion)
        .filter(RubricVersion.question_id == question_id)
        .order_by(RubricVersion.version_number.desc())
        .all()
    )


@router.post("/questions/{question_id}/rubric-versions")
def create_draft_rubric_version(
    question_id: str,
    payload: RubricVersionCreateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    question = _owned_question(db, question_id, user)

    try:
        rubric = payload.rubric
        if payload.apply_instructor_preferences:
            from services.account_settings_service import apply_to_new_draft
            rubric = apply_to_new_draft(db, user, rubric)
            rubric = rubric.model_dump() if hasattr(rubric, 'model_dump') else rubric
            if 'question_definition' in payload.rubric:
                rubric = {**rubric, 'question_definition':payload.rubric['question_definition']}
        return create_rubric_version(
            question=question,
            rubric_json=rubric,
            source=payload.source,
            change_summary=payload.change_summary,
            db=db,
            created_by=user.id,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.put("/rubric-versions/{version_id}")
def update_draft_rubric_version(
    version_id: str,
    payload: RubricVersionUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    version = _owned_rubric_version(db, version_id, user)
    if version.status != "draft":
        raise HTTPException(
            status_code=409,
            detail="Only draft rubric versions can be edited",
        )

    try:
        return update_rubric_version(
            version=version,
            rubric_json=payload.rubric,
            change_summary=payload.change_summary,
            db=db,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post("/rubric-versions/{version_id}/approve")
def approve_draft_rubric_version(
    version_id: str,
    payload: RubricVersionApprovalRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_instructor),
):
    version = _owned_rubric_version(db, version_id, user)

    try:
        approved, regrade_required = approve_rubric_version(
            version=version,
            approved_by=user.id,
            db=db,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error

    record_audit_event(
        db,
        institution_id=user.institution_id,
        actor_id=user.id,
        action="rubric_approved",
        entity_type="rubric_version",
        entity_id=approved.id,
        details={
            "question_id": approved.question_id,
            "version_number": approved.version_number,
            "regrade_required": regrade_required,
        },
    )
    db.commit()

    return {
        "rubric_version": approved,
        "regrade_required": regrade_required,
        "message": (
            "Approved. Existing grading runs retain their original rubric snapshots; "
            "regrade answers explicitly to apply this version."
            if regrade_required
            else "Approved and activated."
        ),
    }
