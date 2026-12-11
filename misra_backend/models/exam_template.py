"""Immutable exam outlines and the version attached to an uploaded paper."""
from datetime import datetime
from uuid import uuid4

from sqlalchemy import CHAR, JSON, DateTime, ForeignKey, Integer, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class ExamTemplateVersion(Base):
    __tablename__ = 'exam_template_versions'
    __table_args__ = (UniqueConstraint('exam_id', 'version_number', name='uq_exam_template_version'),)

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True, default=lambda: str(uuid4()))
    exam_id: Mapped[str] = mapped_column(CHAR(36), ForeignKey('exams.id', ondelete='CASCADE'))
    version_number: Mapped[int] = mapped_column(Integer)
    manifest: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class SubmissionTemplate(Base):
    __tablename__ = 'submission_templates'

    submission_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey('submissions.id', ondelete='CASCADE'), primary_key=True,
    )
    template_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey('exam_template_versions.id', ondelete='CASCADE'), index=True,
    )


class ScanIntake(Base):
    """Reviewed scan proposal, its committed batch, and optional OCR job."""

    __tablename__ = 'scan_intakes'

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True, default=lambda: str(uuid4()))
    template_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey('exam_template_versions.id', ondelete='CASCADE'), index=True,
    )
    scan_sha256: Mapped[str] = mapped_column(CHAR(64))
    proposal: Mapped[dict] = mapped_column(JSON)
    confirmation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    batch_id: Mapped[str | None] = mapped_column(
        CHAR(36), ForeignKey('batches.id', ondelete='CASCADE'), unique=True,
    )
    job_id: Mapped[str | None] = mapped_column(
        CHAR(36), ForeignKey('processing_jobs.id', ondelete='CASCADE'), unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
