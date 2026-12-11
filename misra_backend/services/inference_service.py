"""Explicit task providers with loopback adapters for local inference."""
import base64
import asyncio
import io
import json
import logging
import os
import re
import threading
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
import urllib.request

from PIL import Image
from services.free_model_gateway import DEFAULT_FREE_MODEL, DEFAULT_OPENROUTER_MODEL, FreeCompletion, complete_openrouter, complete_routed
from services.gemini_client import DEFAULT_MODEL, generate as gemini_generate
from services.openrouter_client import OpenRouterError

PROFILE_SUPPORT_VERSION = 8
logger = logging.getLogger(__name__)
_local_model_lock = threading.Lock()


class LocalInferenceError(OpenRouterError):
    """Safe error returned to instructors and classified as a terminal attempt."""


class LocalInferenceInputError(ValueError):
    """Local inference cannot accept the approved evidence for this request."""


class LocalInferenceCapacityError(LocalInferenceError):
    """Ollama could not fit a complete grading request or response."""


class LocalInferenceContextError(LocalInferenceInputError, LocalInferenceCapacityError):
    """Input exceeds a native Ollama request limit."""


def _ollama_error_kind(error):
    if error.code == 413:
        return 'context'
    if error.code not in (400, 500):
        return None
    try:
        detail = json.loads(error.read(4096)).get('error', '')
    except (ValueError, AttributeError, OSError):
        return None
    if not isinstance(detail, str):
        return None
    if re.search(r'(?:exceeds|too long).*context|context.*(?:exceeds|too long)', detail, re.I):
        return 'context'
    if error.code == 500 and re.search(r'\btoken repeat limit reached\b', detail, re.I):
        return 'repeat_limit'
    if error.code == 500 and re.search(
        r'CUDA error|runner.*(?:0xc0000409|3221226505)|server process has terminated:.*0xc0000409',
        detail, re.I,
    ):
        return 'cuda'
    return None


def configuration(task):
    from services.inference_profiles import active_profile
    profile = active_profile()
    if profile:
        if task not in profile['tasks']:
            raise ValueError('The saved inference profile has no route for this task.')
        return dict(profile['tasks'][task])
    inherited = os.getenv('GRADING_PROVIDER', os.getenv('MISRA_AI_PROVIDER', 'gemini')) if task == 'verification' else os.getenv('MISRA_AI_PROVIDER', 'gemini')
    provider = os.getenv(f'{task.upper()}_PROVIDER', inherited)
    model = os.getenv(f'{task.upper()}_MODEL')
    if not model:
        model = (os.getenv('LOCAL_AI_MODEL', '') if provider == 'local' else
                 os.getenv('OPENROUTER_GRADING_MODEL', DEFAULT_FREE_MODEL)
                 if provider == 'openrouter_free' else
                 os.getenv('OPENROUTER_MODEL', DEFAULT_OPENROUTER_MODEL) if provider == 'openrouter' else DEFAULT_MODEL)
    return {'provider': provider, 'model': model}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Local inference redirects are not allowed.')


def _ollama_json(path, *, body=None, timeout=3):
    """Serialize local chat calls so one GPU runs one model at a time."""
    if path != '/api/chat':
        return _ollama_json_unlocked(path, body=body, timeout=timeout)
    from services.grading_control import check_grading_active

    deadline = perf_counter() + timeout
    while True:
        check_grading_active()
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError()
        if _local_model_lock.acquire(timeout=min(remaining, .25)):
            break
    try:
        check_grading_active()
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError()
        return _ollama_json_unlocked(path, body=body, timeout=remaining)
    finally:
        _local_model_lock.release()


def _ollama_json_unlocked(path, *, body=None, timeout=3):
    """No proxy, redirects or unbounded responses for local evidence transport."""
    from services.inference_profiles import active_profile, local_profile
    from services.grading_control import grading_checkpoint
    profile = active_profile() or local_profile()
    if path == '/api/chat' and grading_checkpoint.get():
        return asyncio.run(_cancellable_ollama_chat(profile['local_base_url'] + path, body, timeout))
    request = urllib.request.Request(profile['local_base_url'] + path,
        data=json.dumps(body).encode('utf-8') if body is not None else None,
        headers={'Content-Type': 'application/json'}, method='POST' if body is not None else 'GET')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        data = response.read(2 * 1024 * 1024 + 1)
        if len(data) > 2 * 1024 * 1024:
            raise ValueError('Local response exceeds the allowed size.')
        return json.loads(data)


async def _cancellable_ollama_chat(url, body, timeout, *, check_interval=.75):
    """Cancel the local HTTP request even while Ollama is loading or evaluating."""
    import httpx
    from services.grading_control import check_grading_active

    async def receive():
        try:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
                async with client.stream('POST', url, json=body) as response:
                    limit = 4096 if response.is_error else 2 * 1024 * 1024
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > limit:
                            raise ValueError('Local response exceeds the allowed size.')
                        data.extend(chunk)
                    if response.is_error or response.is_redirect:
                        raise HTTPError(url, response.status_code, response.reason_phrase, {}, io.BytesIO(data))
                    if body.get('stream'):
                        return _ollama_stream_result(url, data, body['model'])
                    return json.loads(data)
        except httpx.TimeoutException as error:
            raise TimeoutError() from error
        except httpx.RequestError as error:
            raise OSError('Local inference connection failed.') from error

    check_grading_active()
    request = asyncio.create_task(asyncio.wait_for(receive(), timeout=timeout))
    try:
        while not (await asyncio.wait((request,), timeout=check_interval))[0]:
            check_grading_active()
        check_grading_active()
        return request.result()
    finally:
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)


def _ollama_stream_result(url, data, model):
    text = []
    final = None
    for line in data.splitlines():
        if not line.strip():
            continue
        frame = json.loads(line)
        if isinstance(frame, dict) and 'error' in frame:
            raise HTTPError(url, 500, 'Local model stream failed', {}, io.BytesIO(line))
        message = frame.get('message') if isinstance(frame, dict) else None
        if (final is not None or not isinstance(message, dict) or frame.get('model') != model
                or message.get('tool_calls') or not isinstance(message.get('content'), str)):
            raise ValueError('Invalid local response frame.')
        text.append(message['content'])
        if frame.get('done') is True:
            final = frame
    if final is None:
        raise ValueError('Local response ended without a final frame.')
    final['message']['content'] = ''.join(text)
    return final


def _encode_local_image(item, count, total_bytes, max_side=None):
    with item.convert('RGB') as image, io.BytesIO() as buffer:
        if max_side:
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        image.save(buffer, format='PNG')
        total_bytes += buffer.tell()
        if count > 30 or buffer.tell() > 16*1024*1024 or total_bytes > 32*1024*1024:
            raise LocalInferenceInputError('Inference images exceed the configured evidence limits.')
        return base64.b64encode(buffer.getvalue()).decode('ascii'), total_bytes, image.size


def _local_hardware_settings():
    from services.inference_profiles import local_hardware_settings

    try:
        return local_hardware_settings()
    except ValueError as error:
        raise LocalInferenceInputError(str(error)) from None


def _ollama_completion(contents, model, *, vision=False, response_schema=None, json_mode=True,
                       local_context_limit=None, compact_text=False, page_ocr=False):
    from services.inference_profiles import (
        TEXT_ONLY_IMAGE_ERROR, VISION_PROFILE, active_profile, use_vision_cpu, vision_cpu_only,
    )
    settings = _local_hardware_settings()
    profile = active_profile()
    items = [contents] if isinstance(contents, str) else list(contents)
    text_parts = []
    images = []
    image_sizes = []
    total_bytes = 0
    for item in items:
        if isinstance(item, str):
            text_parts.append(item)
        elif vision and isinstance(item, Image.Image):
            encoded, total_bytes, size = _encode_local_image(item, len(images) + 1, total_bytes, settings['image_max_side'])
            images.append(encoded)
            image_sizes.append(size)
        elif vision:
            raise LocalInferenceInputError('Unsupported inference input.')
        else:
            raise LocalInferenceInputError(TEXT_ONLY_IMAGE_ERROR)
    prompt = '\n'.join(text_parts)
    prompt_bytes = len(prompt.encode('utf-8'))
    # num_ctx is fixed per model role so Ollama does not reload between calls.
    shared_vision_model = profile['tasks'].get('vision_grading', {}).get('model') == model
    if profile['id'] == VISION_PROFILE:
        shared_vision_model = profile['tasks']['grading']['model'] == model
    context_tokens = settings['vision_num_ctx'] if vision or shared_vision_model else settings['text_num_ctx']
    output_tokens = min(8192, context_tokens // 4)
    slots = (response_schema or {}).get('properties', {}).get('criteria_scores', {}).get('properties', {})
    if compact_text and len(slots) >= 6:
        output_tokens = min(8192, context_tokens // 2)
    if local_context_limit is not None:
        # Recovery reads cap only the output; the KV context stays fixed.
        output_tokens = min(output_tokens, max(1, local_context_limit // 4))
    if not vision and prompt_bytes > context_tokens * 4:
        error_type = LocalInferenceContextError if compact_text else LocalInferenceInputError
        raise error_type(
            f'This grading package exceeds the local request size limit at num_ctx={context_tokens} (model={model}). '
            'Review the evidence or configure sufficient local context.'
        )
    message = {'role': 'user', 'content': prompt}
    if images:
        message['images'] = images
    from services.grading_control import check_grading_active, grading_checkpoint
    body = {'model': model, 'messages': [message], 'stream': compact_text and bool(grading_checkpoint.get()), 'think': False,
        'keep_alive': settings['keep_alive'],
        'options': {'temperature': 0, 'seed': 42, 'num_ctx': context_tokens,
                    'num_predict': output_tokens}}
    if response_schema is not None or json_mode:
        body['format'] = response_schema if response_schema is not None else 'json'
    body.update(truncate=False, shift=False)
    timeout_seconds = settings['timeout_seconds']
    started = perf_counter()
    deadline = started + timeout_seconds
    capacity_retry = None
    can_expand_output = (compact_text or page_ocr) and local_context_limit is None

    def send(request):
        check_grading_active()
        remaining = deadline - perf_counter()
        if remaining <= 0:
            raise TimeoutError()
        if vision and vision_cpu_only():
            request = {**request, 'options': {**request['options'], 'num_gpu': 0}}
        try:
            return _ollama_json('/api/chat', body=request, timeout=remaining)
        except HTTPError as error:
            kind = _ollama_error_kind(error)
            if kind == 'repeat_limit':
                error.close()
                raise LocalInferenceCapacityError('Ollama stopped a repetitive response before completion.') from None
            if kind == 'context':
                error.close()
                error_type = LocalInferenceContextError if compact_text or page_ocr else LocalInferenceInputError
                raise error_type(
                    f'Ollama rejected the input at num_ctx={context_tokens} (model={model}). '
                    'The evidence was not truncated. Review the evidence or configure sufficient local context.'
                ) from None
            if vision and not vision_cpu_only() and kind == 'cuda':
                error.close()
                check_grading_active()
                use_vision_cpu()
                return send(request)
            raise

    def truncated(reply):
        return (isinstance(reply, dict) and reply.get('model') == model and reply.get('done') is True
                and reply.get('done_reason') == 'length' and isinstance(reply.get('message'), dict)
                and not reply['message'].get('tool_calls'))

    logger.info('Local Ollama start model=%s num_ctx=%s num_predict=%s vision=%s image_sizes=%s timeout=%ss',
                model, context_tokens, output_tokens, vision, image_sizes, timeout_seconds)
    try:
        payload = send(body)
        if can_expand_output and truncated(payload):
            prompt_count, output_count = payload.get('prompt_eval_count'), payload.get('eval_count')
            if type(prompt_count) is int and prompt_count > 0 and type(output_count) is int and output_count == output_tokens:
                larger_budget = min(8192, context_tokens // 2, context_tokens - prompt_count)
                if larger_budget > output_tokens:
                    logger.info('Retrying local completion once model=%s num_ctx=%s num_predict=%s -> %s',
                                model, context_tokens, output_tokens, larger_budget)
                    capacity_retry = {'prompt_tokens': prompt_count, 'completion_tokens': output_count,
                                      'initial_output_limit': output_tokens, 'retry_output_limit': larger_budget}
                    output_tokens = larger_budget
                    payload = send({**body, 'options': {**body['options'], 'num_predict': output_tokens}})
    except HTTPError as error:
        error.close()
        elapsed = perf_counter() - started
        logger.warning('Local Ollama error model=%s num_ctx=%s elapsed=%.1fs http=%s',
                       model, context_tokens, elapsed, error.code)
        reason = (f'Model {model} is unavailable. Check the installed models in Ollama.' if error.code == 404
                  else f'Ollama returned HTTP {error.code}. Check the local Ollama server log.')
        if vision and vision_cpu_only():
            reason = 'Ollama could not complete the CPU attempt after the vision GPU runner failed. Check the local Ollama server log.'
        raise LocalInferenceError(reason) from None
    except TimeoutError:
        elapsed = perf_counter() - started
        logger.warning('Local Ollama timeout model=%s num_ctx=%s elapsed=%.1fs',
                       model, context_tokens, elapsed)
        if capacity_retry:
            raise LocalInferenceCapacityError('Ollama ran out of time while retrying the incomplete response.') from None
        raise LocalInferenceError(
            f'Ollama timed out after {elapsed:.0f}s (model={model}, num_ctx={context_tokens}). '
            'Check local model performance before retrying.') from None
    except (OSError, URLError):
        raise LocalInferenceError('Cannot reach Ollama. Start the local Ollama server and check the selected models before retrying.') from None
    except (LocalInferenceInputError, LocalInferenceCapacityError):
        raise
    except (ValueError, TypeError):
        raise LocalInferenceError('Ollama returned an unreadable response. Check the local Ollama server log.') from None
    message = payload.get('message') if isinstance(payload, dict) else None
    text = message.get('content') if isinstance(message, dict) else None
    if truncated(payload):
        prompt_count, output_count = payload.get('prompt_eval_count'), payload.get('eval_count')
        logger.warning('Local Ollama output incomplete model=%s num_ctx=%s num_predict=%s prompt_tokens=%s completion_tokens=%s',
                       model, context_tokens, output_tokens, prompt_count, output_count)
        error_type = LocalInferenceCapacityError if compact_text or page_ocr or local_context_limit is not None else LocalInferenceError
        if (type(prompt_count) is int and type(output_count) is int and 0 <= output_count <= output_tokens
                and prompt_count + output_count >= context_tokens):
            raise error_type('The page and transcription filled Ollama’s context.' if page_ocr else
                             'The evidence and grading response filled Ollama’s context. No proposal was saved from this request.')
        raise error_type('Ollama reached the output limit before finishing. The incomplete response was rejected.')
    if (not isinstance(payload, dict) or payload.get('model') != model or payload.get('done') is not True
            or payload.get('done_reason') != 'stop' or not isinstance(message, dict) or message.get('tool_calls')
            or not isinstance(text, str) or not text.strip()):
        raise LocalInferenceError('Ollama returned an incomplete or mismatched response. Check the local Ollama server log.')
    logger.info('Local Ollama done model=%s num_ctx=%s elapsed=%.1fs prompt_tokens=%s completion_tokens=%s',
                model, context_tokens, perf_counter() - started,
                payload.get('prompt_eval_count'), payload.get('eval_count'))
    return FreeCompletion(text, {'provider': 'local', 'model': model,
        'inference_profile': profile['id'],
        'cpu_vision': vision and vision_cpu_only(),
        'transport': 'ollama', 'image_count': len(images), 'latency_ms': round((perf_counter()-started)*1000),
        'reported_cost_usd': None, 'prompt_tokens': payload.get('prompt_eval_count'),
        'completion_tokens': payload.get('eval_count'), 'context_tokens': context_tokens,
        **({'capacity_retry': capacity_retry} if capacity_retry else {})})


def verification_enabled():
    from services.inference_profiles import active_profile
    profile = active_profile()
    return bool(profile['verification_enabled']) if profile else os.getenv('VERIFICATION_ENABLED', 'true').lower() == 'true'


def _local_completion(contents, model, profile=None):
    settings = _local_hardware_settings()
    endpoint = (profile['local_base_url'] + '/v1' if profile else
                os.getenv('LOCAL_AI_BASE_URL', 'http://127.0.0.1:11434/v1').rstrip('/'))
    url = urlparse(endpoint)
    if url.scheme not in {'http', 'https'} or url.hostname not in {'localhost', '127.0.0.1', '::1'} or url.username or url.password or url.query or url.fragment:
        raise ValueError('LOCAL_AI_BASE_URL must name a loopback inference server.')
    if not model:
        raise ValueError('Set LOCAL_AI_MODEL to an installed model before using local inference.')
    parts = []
    count = total_bytes = 0
    for item in [contents] if isinstance(contents, str) else contents:
        if isinstance(item, str):
            parts.append({'type': 'text', 'text': item})
        elif isinstance(item, Image.Image):
            count += 1
            encoded, total_bytes, _ = _encode_local_image(item, count, total_bytes, settings['image_max_side'])
            parts.append({'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + encoded}})
        else:
            raise ValueError('Unsupported inference input.')
    vision = profile['local_vision'] if profile else os.getenv('LOCAL_AI_VISION', 'false').lower() == 'true'
    if count and not vision:
        raise ValueError('Set LOCAL_AI_VISION=true only for an installed vision model. Images cannot be dropped.')
    body = {'model': model, 'messages': [{'role':'user', 'content':parts}],
            'temperature':0, 'max_tokens':8192, 'stream':False, 'response_format':{'type':'json_object'}}
    request = urllib.request.Request(endpoint+'/chat/completions', data=json.dumps(body).encode(),
                                     headers={'Content-Type':'application/json'}, method='POST')
    started = perf_counter()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=settings['timeout_seconds']) as response:
            payload = json.load(response)
        choice = payload['choices'][0]
        if choice.get('finish_reason') not in {'stop', 'end_turn'}:
            raise ValueError('Incomplete response')
        text = choice['message']['content']
        if not isinstance(text,str) or not text.strip() or payload.get('model',model) != model:
            raise ValueError('Invalid response')
    except Exception:
        raise OpenRouterError('Local model failed or returned an incomplete response; no fallback was attempted.') from None
    usage = payload.get('usage') if isinstance(payload.get('usage'),dict) else {}
    return FreeCompletion(text, {'provider':'local', 'model':model, 'image_count':count,
        'latency_ms':round((perf_counter()-started)*1000), 'reported_cost_usd':None,
        'prompt_tokens':usage.get('prompt_tokens'), 'completion_tokens':usage.get('completion_tokens')})


def complete(contents, task='grading', json_mode=True, *, response_schema: dict | None = None, exclude_models=(),
             local_context_limit: int | None = None):
    from services.grading_control import check_grading_active
    check_grading_active()
    result = _complete(contents, task, json_mode, response_schema, exclude_models, local_context_limit)
    check_grading_active()
    return result


def _complete(contents, task, json_mode, response_schema, exclude_models, local_context_limit=None):
    config = configuration(task)
    if config['provider'] == 'openrouter_free':
        return complete_routed(contents, model=config['model'], response_schema=response_schema,
                               exclude_models=exclude_models)
    if config['provider'] == 'openrouter':
        return complete_openrouter(contents, model=config['model'], response_schema=response_schema)
    if config['provider'] == 'local':
        from services.inference_profiles import CONFIGURED_PROFILE, FULL_LOCAL_PROFILE, VISION_PROFILE, active_profile
        profile = active_profile()
        if profile and profile['id'] != CONFIGURED_PROFILE:
            grading_task = task in {'grading', 'verification'}
            vision = profile['id'] == VISION_PROFILE and grading_task
            if profile['id'] == FULL_LOCAL_PROFILE:
                vision = task == 'ocr'
                if grading_task and not isinstance(contents, str):
                    contents = list(contents)
                    if any(isinstance(item, Image.Image) for item in contents):
                        config = profile['tasks']['vision_grading']
                        vision = True
            return _ollama_completion(contents, config['model'], vision=vision,
                response_schema=response_schema if vision or grading_task or task == 'setup' else None,
                json_mode=json_mode if task == 'ocr' else True, local_context_limit=local_context_limit,
                compact_text=grading_task, page_ocr=task == 'ocr' and response_schema is not None)
        return _local_completion(contents, config['model'], profile) if profile else _local_completion(contents, config['model'])
    if config['provider'] == 'gemini':
        return FreeCompletion(gemini_generate(contents, model=config['model'], json_mode=json_mode), config)
    raise ValueError(f'Unsupported {task} provider. Select gemini, openrouter, openrouter_free or local.')


def generate_ocr(contents, json_mode=False, *, local_context_limit: int | None = None, response_schema=None, **kwargs):
    return complete(contents, task='ocr', json_mode=json_mode, local_context_limit=local_context_limit,
                    response_schema=response_schema).text


def generate_setup(contents, json_mode=False, *, response_schema=None, **kwargs):
    from services.inference_profiles import active_profile
    profile = active_profile()
    items = [contents] if isinstance(contents, str) else list(contents)
    if profile and profile['setup_images_use_ocr'] and any(isinstance(item, Image.Image) for item in items):
        # Reading setup page images uses the selected page-reading model.
        return complete(items, task='ocr', json_mode=json_mode).text
    return complete(items, task='setup', json_mode=json_mode, response_schema=response_schema).text
