"""Create the release and immutable PDF tables on an existing MISRA database."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from database import engine
from models import GradeRelease, GradeReleasePdfChunk


if __name__ == '__main__':
    GradeRelease.__table__.create(engine, checkfirst=True)
    GradeReleasePdfChunk.__table__.create(engine, checkfirst=True)
