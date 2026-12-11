"""Request-scoped, versioned inference choices; never mutate process settings."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import os
import re
from urllib.parse import urlparse

LOCAL_PROFILE = 'local_qwen_gemini_v1'
VISION_PROFILE = 'local_qwen_vision_gemini_v1'
FULL_LOCAL_PROFILE = 'local_qwen_all_v1'


def _whole_env(name, default, *, minimum, maximum):
    raw = os.getenv(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f'{name} must be a whole number.') from None
    if not minimum <= value <= maximum:
        raise ValueError(f'{name} must be between {minimum} and {maximum}.')
    return value


# Local roles have separate, fixed context sizes. Changing num_ctx between calls
# to the same model forces Ollama to reload it, so keep these values stable.
LOCAL_MODEL = os.getenv('LOCAL_TEXT_MODEL', 'qwen3:4b-instruct')
VISION_MODEL = os.getenv('LOCAL_VISION_MODEL', 'qwen3-vl:2b-instruct')
VISION_NUM_CTX = 6144
TEXT_NUM_CTX = 6144
LOCAL_TIMEOUT_SECONDS = 180
LOCAL_IMAGE_MAX_SIDE = 1024
LOCAL_KEEP_ALIVE = '30m'


def local_hardware_settings():
    """Validate local hardware settings without making them a startup dependency."""
    return {
        'vision_num_ctx': _whole_env('LOCAL_VISION_NUM_CTX', VISION_NUM_CTX, minimum=1024, maximum=131072),
        'text_num_ctx': _whole_env('LOCAL_TEXT_NUM_CTX', TEXT_NUM_CTX, minimum=1024, maximum=131072),
        'timeout_seconds': _whole_env('LOCAL_TIMEOUT_SECONDS', LOCAL_TIMEOUT_SECONDS, minimum=10, maximum=3600),
        'image_max_side': _whole_env('LOCAL_VISION_IMAGE_MAX_SIDE', LOCAL_IMAGE_MAX_SIDE, minimum=256, maximum=4096),
        'keep_alive': os.getenv('LOCAL_KEEP_ALIVE', '').strip() or LOCAL_KEEP_ALIVE,
    }

LOCAL_PROFILES = {LOCAL_PROFILE: LOCAL_MODEL, VISION_PROFILE: VISION_MODEL, FULL_LOCAL_PROFILE: LOCAL_MODEL}
PROFILE_HEADER = 'X-Misra-Inference-Profile'
CONFIGURED_PROFILE = 'configured'
CONFIGURED_TASKS = ('ocr', 'setup', 'grading', 'verification')
TEXT_ONLY_IMAGE_ERROR = 'Local Qwen grades text only. Required images cannot be omitted. Review the original work or choose a configured vision-capable setup.'
_active = ContextVar('misra_inference_profile', default=None)
_cpu_vision = ContextVar('misra_cpu_vision', default=False)


def loopback_url(value):
    parsed = urlparse(value)
    if (parsed.scheme not in {'http', 'https'} or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path.rstrip('/') not in {'', '/v1'}):
        raise ValueError('Local inference requires a loopback Ollama URL without credentials or query parameters.')
    # Accessing port also rejects malformed port strings before any network call.
    parsed.port
    return value.rstrip('/').removesuffix('/v1')


def _profile(base_url, profile_id, *, text_model=LOCAL_MODEL, vision_model=VISION_MODEL):
    grading_model = vision_model if profile_id == VISION_PROFILE else text_model
    return {
        'id': profile_id, 'version': 1,
        'tasks': {
            'ocr': ({'provider': 'local', 'model': vision_model} if profile_id == FULL_LOCAL_PROFILE
                    else {'provider': 'gemini', 'model': 'gemini-2.5-flash'}),
            'setup': {'provider': 'local', 'model': text_model},
            **{task: {'provider': 'local', 'model': grading_model}
               for task in ('grading', 'verification')},
            **({'vision_grading': {'provider': 'local', 'model': vision_model}}
               if profile_id == FULL_LOCAL_PROFILE else {}),
        },
        'verification_enabled': True,
        'setup_images_use_ocr': True,
        'local_base_url': loopback_url(base_url),
    }


def local_profile(profile_id=LOCAL_PROFILE):
    return _profile(os.getenv('LOCAL_AI_BASE_URL', 'http://127.0.0.1:11434/v1'), profile_id)


def capture_job_profile():
    """Freeze the request's routing policy before the job is committed."""
    from services.inference_service import configuration
    from services.free_model_gateway import paid_fallback_enabled

    profile = active_profile()
    if profile is not None:
        return profile
    tasks = {task: configuration(task) for task in CONFIGURED_TASKS}
    snapshot = {
        'id': CONFIGURED_PROFILE, 'version': 1, 'tasks': tasks,
        'verification_enabled': os.getenv('VERIFICATION_ENABLED', 'true').lower() == 'true',
        'setup_images_use_ocr': False, 'paid_fallback': paid_fallback_enabled(),
    }
    if any(task['provider'] == 'local' for task in tasks.values()):
        snapshot['local_base_url'] = loopback_url(os.getenv('LOCAL_AI_BASE_URL', 'http://127.0.0.1:11434/v1'))
        snapshot['local_vision'] = os.getenv('LOCAL_AI_VISION', 'false').lower() == 'true'
    return validate_snapshot(snapshot)


def _validate_configured(snapshot):
    keys = {'id', 'version', 'tasks', 'verification_enabled', 'setup_images_use_ocr', 'paid_fallback'}
    tasks = snapshot.get('tasks')
    if (snapshot.get('version') != 1 or not isinstance(tasks, dict) or set(tasks) != set(CONFIGURED_TASKS)
            or snapshot.get('setup_images_use_ocr') is not False
            or any(type(snapshot.get(key)) is not bool for key in ('verification_enabled', 'paid_fallback'))):
        raise ValueError('Invalid saved server inference profile.')
    for task in tasks.values():
        if (not isinstance(task, dict) or set(task) != {'provider', 'model'}
                or task['provider'] not in ('gemini', 'local', 'openrouter_free', 'openrouter')
                or not isinstance(task['model'], str) or not 0 < len(task['model']) <= 120):
            raise ValueError('Unknown provider or invalid model in saved server inference profile.')
    if any(task['provider'] == 'local' for task in tasks.values()):
        keys.update(('local_base_url', 'local_vision'))
        if type(snapshot.get('local_vision')) is not bool:
            raise ValueError('Invalid saved local vision configuration.')
        loopback_url(snapshot.get('local_base_url', ''))
    if set(snapshot) != keys:
        raise ValueError('Invalid saved server inference profile.')


def validate_snapshot(snapshot):
    if snapshot is None:
        return None
    if not isinstance(snapshot, dict):
        raise ValueError('Invalid saved inference profile.')
    profile_id = snapshot.get('id')
    if profile_id == CONFIGURED_PROFILE:
        _validate_configured(snapshot)
        return deepcopy(snapshot)
    if not isinstance(profile_id, str) or profile_id not in LOCAL_PROFILES:
        raise ValueError('Unknown saved inference profile.')
    try:
        tasks = snapshot['tasks']
        text_model = tasks['setup']['model']
        vision_task = {FULL_LOCAL_PROFILE: 'vision_grading', VISION_PROFILE: 'grading'}.get(profile_id)
        vision_model = tasks[vision_task]['model'] if vision_task else VISION_MODEL
    except (KeyError, TypeError):
        raise ValueError('Invalid saved local inference tasks.') from None
    if any(not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9._:/-]{1,120}', model)
           for model in (text_model, vision_model)):
        raise ValueError('Invalid model name in saved local inference tasks.')
    expected = _profile(snapshot.get('local_base_url', ''), profile_id,
                        text_model=text_model, vision_model=vision_model)
    limits = {
        'context_tokens': 32768, 'max_output_tokens': 8192,
        'vision_num_ctx': VISION_NUM_CTX, 'text_num_ctx': TEXT_NUM_CTX,
        'local_timeout_seconds': LOCAL_TIMEOUT_SECONDS,
        'local_keep_alive': LOCAL_KEEP_ALIVE, 'image_max_side': LOCAL_IMAGE_MAX_SIDE,
    }
    legacy_keys = set(snapshot) - set(expected)
    if legacy_keys == limits.keys() or legacy_keys == {'context_tokens', 'max_output_tokens'}:
        if any(type(snapshot[key]) is not type(limits[key]) for key in legacy_keys):
            raise ValueError('Invalid legacy local inference settings.')
        if snapshot['context_tokens'] != 32768 or snapshot['max_output_tokens'] != 8192:
            raise ValueError('Invalid legacy local inference limits.')
    elif legacy_keys:
        raise ValueError('Unknown or altered saved inference profile. No inference was started.')
    if {key: snapshot[key] for key in snapshot if key not in legacy_keys} != expected:
        raise ValueError('Unknown or altered saved inference profile. No inference was started.')
    return expected


def active_profile():
    return deepcopy(_active.get())


def activate(snapshot):
    return _active.set(validate_snapshot(snapshot)), _cpu_vision.set(False)


def reset(tokens):
    token, cpu_token = tokens
    _cpu_vision.reset(cpu_token)
    _active.reset(token)


def vision_cpu_only():
    return _cpu_vision.get()


def use_vision_cpu():
    _cpu_vision.set(True)


@contextmanager
def profile_scope(snapshot):
    token = activate(snapshot)
    try:
        yield
    finally:
        reset(token)


def install_profile_middleware(app):
    from fastapi.responses import JSONResponse

    @app.middleware('http')
    async def selected_inference_profile(request, call_next):
        if request.url.path.startswith('/api/auth/'):
            # A local model misconfiguration must never block sign-in/recovery.
            with profile_scope(None):
                return await call_next(request)
        selected = request.headers.get(PROFILE_HEADER, 'configured')
        if selected != 'configured' and selected not in LOCAL_PROFILES:
            return JSONResponse(status_code=422, content={'detail': 'Unknown AI setup. Reload Settings and choose an available setup.'})
        try:
            snapshot = local_profile(selected) if selected in LOCAL_PROFILES else None
            token = activate(snapshot)
        except (ValueError, TypeError):
            return JSONResponse(status_code=503, content={'detail': 'The local AI setup is invalid. Check the loopback Ollama configuration.'})
        try:
            return await call_next(request)
        finally:
            reset(token)


def execute_profile_job(processing_job_id):
    """Versioned RQ target: an old worker must fail before sending any evidence."""
    from services import grading_service, inference_service, job_execution_service
    if not all(getattr(module, 'PROFILE_SUPPORT_VERSION', 0) == version for module, version in (
        (grading_service, 3), (inference_service, 8), (job_execution_service, 4)
    )):
        from database import SessionLocal
        from models import ProcessingJob
        with SessionLocal() as db:
            job = db.get(ProcessingJob, processing_job_id)
            if job and job.status not in {'completed', 'failed'}:
                job.status = 'failed'
                job.error_message = 'Restart the API and RQ worker, then retry this job. No inference was started; the worker has older AI-routing code.'
                job.progress_message = 'Worker restart required'
                db.commit()
        raise ValueError('Worker restart required before running a saved local AI setup.')
    return job_execution_service.execute_processing_job(processing_job_id)
