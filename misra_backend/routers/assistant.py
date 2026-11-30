"""Read-only navigation assistance for the instructor workspace."""
from collections import defaultdict, deque
from datetime import datetime, timedelta
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from models import User
from services.auth_dependencies import require_instructor


router = APIRouter(prefix='/api/assistant', tags=['assistant'])

_WINDOW = timedelta(minutes=1)
_LIMIT = 20
_requests: dict[str, deque[datetime]] = defaultdict(deque)
_lock = Lock()

PAGES = {
    'dashboard': ('Dashboard', 'dashboard.html'),
    'assessments': ('Exams', 'assessments.html'),
    'setup': ('Prepare exam', 'setup.html'),
    'upload': ('Upload papers', 'upload.html'),
    'extraction': ('Check extraction', 'extraction.html'),
    'grading': ('Grade & review', 'grading.html'),
    'reviews': ('Review queue', 'reviews.html'),
    'results': ('Export grades', 'results.html'),
    'feedback': ('Class feedback', 'feedback.html'),
    'activity': ('Activity', 'activity.html'),
    'course-library': ('Course library', 'course-library.html'),
    'account': ('Settings', 'account.html'),
    'history': ('History', 'history.html'),
}


class NavigateRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    route: str = Field(default='dashboard', max_length=40)
    exam_id: str | None = Field(default=None, max_length=80, pattern=r'^[A-Za-z0-9-]+$')
    submission_id: str | None = Field(default=None, max_length=80, pattern=r'^[A-Za-z0-9-]+$')
    locale: str = Field(default='en', max_length=20)

    @field_validator('question')
    @classmethod
    def plain_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('Ask a navigation question.')
        return value


def _rate_limit(user: User) -> None:
    now = datetime.now()
    with _lock:
        bucket = _requests[user.id]
        while bucket and bucket[0] <= now - _WINDOW:
            bucket.popleft()
        if len(bucket) >= _LIMIT:
            raise HTTPException(429, 'Navigation help is temporarily busy. Try again in a minute.')
        bucket.append(now)


def _href(page: str, payload: NavigateRequest) -> str:
    label, file_name = PAGES[page]
    query = []
    if payload.exam_id and page in {'setup', 'upload', 'extraction', 'grading', 'reviews', 'results', 'feedback', 'history'}:
        query.append('exam_id=' + payload.exam_id)
    if payload.submission_id and page in {'extraction', 'grading', 'history'}:
        query.append('submission_id=' + payload.submission_id)
    return file_name + (('?' + '&'.join(query)) if query else '')


def _answer(payload: NavigateRequest) -> tuple[str, str]:
    text = payload.question.casefold()
    intents = [
        (('rubric', 'marking guide', 'answer key', 'criterion'), 'setup', 'Prepare exam contains questions, answer keys and the marking guide.'),
        (('upload', 'paper', 'scan'), 'upload', 'Upload papers, then check extraction before grading.'),
        (('extract', 'mapping', 'ocr', 'wrong question'), 'extraction', 'Check extraction to inspect answer mapping and OCR text.'),
        (('grade', 'mark', 'review'), 'grading', 'Grade & review shows the proposal beside the original work.'),
        (('pause', 'stop', 'cancel', 'activity', 'stuck'), 'activity', 'Activity shows saved background work and its current status.'),
        (('export', 'download', 'result', 'csv'), 'results', 'Export grades checks readiness before download.'),
        (('course', 'library', 'chapter', 'material'), 'course-library', 'Course library contains teaching material used as course evidence.'),
        (('setting', 'password', 'language', 'model'), 'account', 'Settings contains account, language and AI service options.'),
    ]
    for words, page, reply in intents:
        if any(word in text for word in words):
            return page, reply
    page = payload.route if payload.route in PAGES else 'dashboard'
    return page, 'I can help you find the relevant instructor page. Choose one of the links below.'


@router.post('/navigate')
def navigate(payload: NavigateRequest, user: User = Depends(require_instructor)):
    """Return bounded links only. No assessment, paper, grade, or OCR content is read."""
    _rate_limit(user)
    page, reply = _answer(payload)
    label = PAGES[page][0]
    return {'reply': reply, 'actions': [{'label': label, 'href': _href(page, payload)}]}
