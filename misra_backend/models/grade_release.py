from datetime import datetime

from sqlalchemy import CHAR, DateTime, ForeignKey, ForeignKeyConstraint, Integer, JSON, LargeBinary, func
from sqlalchemy.dialects.mysql import MEDIUMBLOB
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class GradeRelease(Base):
    __tablename__ = 'grade_releases'

    exam_id: Mapped[str] = mapped_column(ForeignKey('exams.id', ondelete='RESTRICT'), primary_key=True)
    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    actor_id: Mapped[str] = mapped_column(CHAR(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    snapshot: Mapped[dict] = mapped_column(JSON)


class GradeReleasePdfChunk(Base):
    __tablename__ = 'grade_release_pdf_chunks'
    __table_args__ = (ForeignKeyConstraint(
        ('exam_id', 'release_id'), ('grade_releases.exam_id', 'grade_releases.id'), ondelete='RESTRICT',
    ),)

    exam_id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    release_id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    paper_id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), 'mysql', 'mariadb'))
