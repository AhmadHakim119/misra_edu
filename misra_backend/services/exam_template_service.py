"""Persist confirmed outlines independently of rubric approval and paper OCR."""
from hashlib import sha256
from pathlib import Path

from sqlalchemy import inspect, select

from models import Exam, ExamTemplateVersion, Question, SubmissionTemplate
from schemas.exam_template import ConfirmedTemplate, TemplateOutline, TemplateVersionRecord
from services.audit_service import record_audit_event
from services.grading_scope_service import is_paper_question


TEMPLATE_DIR = Path(__file__).resolve().parents[1] / 'storage' / 'uploads' / 'exam_templates'
MAX_TEMPLATE_BYTES = 25 * 1024 * 1024


class TemplateConflict(ValueError):
    pass


def schema_available(db):
    schema = inspect(db.connection())
    return schema.has_table(ExamTemplateVersion.__tablename__) and schema.has_table(SubmissionTemplate.__tablename__)


def current_template(db, exam_id, *, lock=False):
    if not schema_available(db):
        return None
    query = (select(ExamTemplateVersion).where(ExamTemplateVersion.exam_id == exam_id)
             .order_by(ExamTemplateVersion.version_number.desc()).limit(1))
    return db.scalar(query.with_for_update() if lock else query)


def get_template_version(db, exam_id, template_id):
    return db.scalar(select(ExamTemplateVersion).where(
        ExamTemplateVersion.id == template_id, ExamTemplateVersion.exam_id == exam_id,
    ))


def describe_template(version):
    template = ConfirmedTemplate.model_validate(version.manifest)
    return TemplateVersionRecord(id=version.id, version_number=version.version_number,
                                 blank_pdf_sha256=template.blank_pdf_sha256,
                                 pages=template.pages, settings=template.settings)


def load_saved_template(version):
    from services.template_alignment_service import hash_manifest

    template = ConfirmedTemplate.model_validate(version.manifest)
    if template.exam_id != version.exam_id or template.manifest_sha256 != hash_manifest(template):
        raise ValueError('The saved template outline failed its integrity check.')
    path = TEMPLATE_DIR / template.blank_pdf
    if path.is_symlink() or path.resolve().parent != TEMPLATE_DIR.resolve():
        raise ValueError('The saved template file is outside private template storage.')
    with path.open('rb') as stream:
        blank = stream.read(MAX_TEMPLATE_BYTES + 1)
    if len(blank) > MAX_TEMPLATE_BYTES or sha256(blank).hexdigest() != template.blank_pdf_sha256:
        raise ValueError('The saved blank template PDF failed its integrity check.')
    return template, blank


def save_template(db, exam, actor, stored, outline: TemplateOutline):
    from services.template_alignment_service import hash_manifest

    if stored.extension != '.pdf' or stored.page_count != len(outline.pages):
        raise ValueError('Upload a blank PDF with one outline entry for every page.')
    with stored.path.open('rb') as stream:
        blank = stream.read(MAX_TEMPLATE_BYTES + 1)
    if len(blank) > MAX_TEMPLATE_BYTES:
        raise ValueError('The blank template PDF must be at most 25 MB.')
    digest = sha256(blank).hexdigest()

    # Serialize version numbering across concurrent confirmations of this exam.
    if not db.query(Exam).filter(Exam.id == exam.id, Exam.institution_id == actor.institution_id).with_for_update().first():
        raise TemplateConflict('This assessment is no longer available.')
    current = current_template(db, exam.id, lock=True)
    number = current.version_number if current else 0
    if current:
        previous = ConfirmedTemplate.model_validate(current.manifest)
        if (outline.expected_version in (number, number - 1) and previous.blank_pdf_sha256 == digest
                and previous.pages == outline.pages and previous.settings == outline.settings):
            return current, False
    if outline.expected_version != number:
        raise TemplateConflict('Another template version was confirmed. Reload the current outline before saving.')

    known = {question.question_number for question in db.scalars(select(Question).where(Question.exam_id == exam.id))
             if is_paper_question(question)}
    mapped = {region.question_number for page in outline.pages for region in page.regions}
    if not known or mapped != known:
        raise ValueError('Map every active paper question and leave out removed or externally assessed questions.')
    template = ConfirmedTemplate(schema_version=1, institution_id=exam.institution_id, exam_id=exam.id,
                                 blank_pdf=stored.path.name, blank_pdf_sha256=digest, pages=outline.pages,
                                 settings=outline.settings, confirmed_by=actor.id, manifest_sha256='0' * 64)
    template = template.model_copy(update={'manifest_sha256': hash_manifest(template)})
    version = ExamTemplateVersion(exam_id=exam.id, version_number=number + 1, manifest=template.model_dump())
    db.add(version)
    db.flush()
    record_audit_event(db, institution_id=exam.institution_id, actor_id=actor.id,
                       action='exam_template_confirmed', entity_type='exam', entity_id=exam.id,
                       details={'template_id': version.id, 'version_number': version.version_number})
    return version, True


def bind_template(db, version, submissions):
    if version is not None:
        db.flush()
        db.add_all(SubmissionTemplate(submission_id=paper.id, template_id=version.id) for paper in submissions)


def template_for_submission(db, submission):
    if not schema_available(db):
        return None
    version = db.scalar(select(ExamTemplateVersion).join(SubmissionTemplate).where(
        SubmissionTemplate.submission_id == submission.id,
    ))
    if version is None:
        return None
    template, blank = load_saved_template(version)
    if (template.institution_id, template.exam_id) != (submission.institution_id, submission.exam_id):
        raise ValueError('The saved template does not belong to this paper.')
    return template, blank
