"""Paper-scoped geometry findings and instructor observations for extraction."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_

from models import ProcessingJob


TEMPLATE_STOP = "Template checks need instructor review before extraction can continue."


class TemplateReviewRequired(ValueError):
    def __init__(self, review):
        super().__init__(TEMPLATE_STOP)
        self.review = review


class TemplateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt_id: str = Field(min_length=32, max_length=32)
    version: int = Field(ge=0)
    finding_id: int = Field(ge=0)
    observation: Literal["circled_choice", "continuation", "no_answer", "page_issue", "unclear"]
    note: str = Field(default="", max_length=500)


def check_template(submission, file_bytes, *, db=None):
    saved = None
    if db is not None:
        from services.exam_template_service import template_for_submission
        saved = template_for_submission(db, submission)
    if saved is None:
        filename = os.getenv("MISRA_CONFIRMED_TEMPLATE_FILE", "").strip()
        if not filename:
            return
        from services.template_alignment_service import read_template
        saved = read_template(Path(filename))
    template, blank = saved
    if (submission.institution_id, submission.exam_id) != (template.institution_id, template.exam_id):
        return
    from services.template_alignment_service import _box_pixels, render_pages, source_box, verify_pages

    if not file_bytes.startswith(b"%PDF-"):
        raise ValueError("This assessment requires a PDF for template verification.")
    scans = render_pages(file_bytes)
    report, aligned = verify_pages(scans, render_pages(blank), template.pages, template.settings)
    if report["verdict"] == "auto-pass":
        return {page.scan_index: page for page in aligned}
    by_index = {page.scan_index: page for page in aligned}
    findings = []

    def add(code, page_index=None, **fields):
        findings.append(dict(id=len(findings), code=code, page_index=page_index, **fields))

    for index, row in enumerate(report["pages"]):
        page = by_index.get(index)
        if page is None:
            add("low_or_ambiguous_alignment", index, candidate_page=row.get("candidate_template_page"))
            continue
        for region in page.regions:
            layout = next(item for item in template.pages[page.template_index].regions
                          if item.question_number == region["question_number"])
            height, width = page.warped.shape[:2]
            for cell in region["empty_response_cells"]:
                box = layout.required_ink_boxes[cell - 1]
                add("response_cell_unconfirmed", index, question_number=region["question_number"],
                    cell=cell, box=source_box(page, _box_pixels(box, height, width)))
        if row.get("overflow_pixels") is not None:
            add("overflow_ink", index, box=source_box(page, row["overflow_pixels"]))
    for code in ("page_count_mismatch", "duplicate_page", "missing_page", "shuffled_pages"):
        if code in report["reasons"]:
            add(code, missing_pages=report["missing_template_pages"], duplicate_pages=report["duplicated_template_pages"])
    raise TemplateReviewRequired({
        "attempt_id": uuid4().hex, "version": 0, "template_sha256": template.manifest_sha256,
        "document_sha256": sha256(file_bytes).hexdigest(), "page_count": len(scans),
        "findings": findings, "decisions": {},
    })


def latest_template_job(db, submission, *, lock=False):
    if submission.error_message != TEMPLATE_STOP:
        return None
    scope = ProcessingJob.submission_id == submission.id
    if submission.batch_id:
        scope = or_(scope, and_(ProcessingJob.batch_id == submission.batch_id,
                                ProcessingJob.job_type == "ocr_batch"))
    query = db.query(ProcessingJob).filter(
        ProcessingJob.institution_id == submission.institution_id,
        scope,
    ).order_by(ProcessingJob.created_at.desc(), ProcessingJob.started_at.desc(), ProcessingJob.id.desc())
    if lock:
        query = query.populate_existing().with_for_update()
    return next((job for job in query if submission.id in (job.payload or {}).get("template_reviews", {})), None)


def get_template_review(db, submission):
    job = latest_template_job(db, submission)
    return job.payload["template_reviews"][submission.id] if job else None


def remember_template_review(job, submission, review):
    if job.institution_id != submission.institution_id or (
        job.submission_id != submission.id and
        (not submission.batch_id or job.batch_id != submission.batch_id or job.job_type != "ocr_batch")
    ):
        raise ValueError("Extraction job does not belong to this paper.")
    payload = job.payload or {}
    reviews = payload.get("template_reviews", {})
    previous = reviews.get(submission.id)
    identity_fields = ("template_sha256", "document_sha256", "findings")
    if previous and all(previous[field] == review[field] for field in identity_fields):
        return
    job.payload = {**payload, "template_reviews": {**reviews, submission.id: review}}
    if previous:
        job.payload = {**job.payload, "superseded_template_reviews": {
            **payload.get("superseded_template_reviews", {}), previous["attempt_id"]: previous,
        }}


def save_template_decision(db, submission, actor_id, request):
    job = latest_template_job(db, submission, lock=True)
    review = job.payload["template_reviews"][submission.id] if job else None
    if not review or job.status not in {"failed", "completed"} or review["attempt_id"] != request.attempt_id:
        raise ValueError("The paper has a different extraction attempt. Refresh the paper and review it again.")
    finding = next((item for item in review["findings"] if item["id"] == request.finding_id), None)
    if not finding:
        raise ValueError("This finding is no longer available.")
    value = {"observation": request.observation, "note": request.note.strip()}
    key = str(request.finding_id)
    previous = review["decisions"].get(key)
    if previous and all(previous[field] == content for field, content in value.items()):
        return review
    if review["version"] != request.version:
        raise ValueError("Another review was saved. Your edit is still open. Refresh before saving again.")
    options = {
        "response_cell_unconfirmed": {"circled_choice", "no_answer", "unclear"},
        "overflow_ink": {"continuation", "circled_choice", "no_answer", "unclear"},
    }
    if request.observation not in options.get(finding["code"], {"page_issue", "unclear"}):
        raise ValueError("Choose an observation that applies to this finding.")
    if request.observation in {"circled_choice", "continuation"} and not value["note"]:
        raise ValueError("Describe the visible choice or the question this work continues.")
    saved = {**value, "actor_id": actor_id, "saved_at": datetime.now(timezone.utc).isoformat()}
    review = {**review, "version": review["version"] + 1, "decisions": {**review["decisions"], key: saved}}
    job.payload = {**job.payload, "template_reviews": {**job.payload["template_reviews"], submission.id: review}}
    db.commit()
    return review
