"""Hybrid UI profile contracts: synthetic data, mocked transports, no inference."""
import asyncio
from copy import deepcopy
import io
import json
import os
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, MockTransport
from PIL import Image
from services.inference_profiles import (
    FULL_LOCAL_PROFILE, LOCAL_IMAGE_MAX_SIDE, LOCAL_KEEP_ALIVE, LOCAL_MODEL, LOCAL_PROFILE, LOCAL_TIMEOUT_SECONDS,
    TEXT_NUM_CTX, TEXT_ONLY_IMAGE_ERROR, VISION_MODEL, VISION_NUM_CTX, VISION_PROFILE, active_profile, install_profile_middleware, local_profile,
    loopback_url, profile_scope, validate_snapshot,
)
from services.inference_service import complete, configuration, generate_setup, verification_enabled
from services.free_model_gateway import FreeCompletion
from services.openrouter_client import OpenRouterError


def local_verification_response(*ids):
    return {'criteria': {identifier: {'verdict': 'needs_review', 'explanation': 'Check the work.',
        'decision_check': {'criterion_kind': 'other', 'method_status': 'not_assessed',
                           'alternative_method': 'none', 'work_status': 'unclear',
                           'error_type': 'unclear', 'error_origin': 'unclear', 'policy_status': 'clear',
                           'reason': 'The evidence needs review.'}} for identifier in ids}, 'summary': 'Review required.'}


class InferenceProfileTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'LOCAL_AI_BASE_URL': 'http://127.0.0.1:11434/v1',
            'MISRA_AI_PROVIDER': 'gemini', 'GRADING_PROVIDER': 'gemini', 'GRADING_MODEL': 'gemini-2.5-flash',
            'VERIFICATION_ENABLED': 'false'})
        env.start(); self.addCleanup(env.stop)

    def test_task_routing_and_verification_are_scoped_and_restored(self):
        original = dict(os.environ)
        with profile_scope(local_profile()):
            self.assertEqual(configuration('ocr'), {'provider': 'gemini', 'model': 'gemini-2.5-flash'})
            for task in ('setup', 'grading', 'verification'):
                self.assertEqual(configuration(task), {'provider': 'local', 'model': 'qwen3:4b-instruct'})
            self.assertTrue(verification_enabled())
        self.assertEqual(configuration('grading')['provider'], 'gemini')
        self.assertFalse(verification_enabled())
        self.assertEqual(dict(os.environ), original)

    def test_ollama_connection_cancels_before_a_response_arrives(self):
        from services.grading_control import GradingStopped, grading_checkpoint
        from services.inference_service import _cancellable_ollama_chat

        async def exercise():
            started = asyncio.Event()
            closed = asyncio.Event()

            async def waiting_server(request):
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    closed.set()

            def checkpoint(**kwargs):
                if started.is_set():
                    raise GradingStopped()

            token = grading_checkpoint.set(checkpoint)
            try:
                with patch('httpx.AsyncClient', side_effect=lambda **options: AsyncClient(
                    transport=MockTransport(waiting_server), **options)):
                    with self.assertRaises(GradingStopped):
                        await asyncio.wait_for(_cancellable_ollama_chat('http://127.0.0.1/api/chat', {}, 900, check_interval=.01), 1)
                self.assertTrue(closed.is_set())
            finally:
                grading_checkpoint.reset(token)

        asyncio.run(exercise())

    def test_worker_text_stream_requires_a_complete_final_frame(self):
        from httpx import Response
        from services.grading_control import grading_checkpoint
        from services.inference_service import LocalInferenceError

        pieces = [
            {'model': LOCAL_MODEL, 'done': False, 'message': {'content': '{"test":'}},
            {'model': LOCAL_MODEL, 'done': False, 'message': {'content': 'true}'}},
            {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'stop', 'message': {'content': ''}},
        ]

        def server(request):
            self.assertTrue(json.loads(request.content)['stream'])
            return Response(200, content='\n'.join(json.dumps(frame) for frame in pieces))

        token = grading_checkpoint.set(lambda **kwargs: None)
        try:
            with profile_scope(local_profile()), patch('httpx.AsyncClient', side_effect=lambda **options: AsyncClient(
                    transport=MockTransport(server), **options)):
                self.assertEqual(complete('Synthetic evidence', task='grading').text, '{"test":true}')
                pieces.pop()
                with self.assertRaises(LocalInferenceError):
                    complete('Synthetic evidence', task='grading')
        finally:
            grading_checkpoint.reset(token)

    def test_concurrent_requests_cannot_change_each_others_provider(self):
        async def worker(profile):
            with profile_scope(profile):
                await asyncio.sleep(0)
                return configuration('grading')['provider']
        async def exercise():
            return await asyncio.gather(worker(local_profile()), worker(None))
        self.assertEqual(asyncio.run(exercise()), ['local', 'gemini'])
        self.assertIsNone(active_profile())

    def test_snapshot_is_independent_of_changed_worker_environment(self):
        snapshot = local_profile()
        with patch.dict(os.environ, {'LOCAL_AI_BASE_URL': 'http://example.invalid/v1'}):
            with profile_scope(snapshot):
                returned = active_profile(); returned['tasks']['grading']['model'] = 'changed'
                self.assertEqual(configuration('grading')['model'], 'qwen3:4b-instruct')
                self.assertEqual(active_profile()['local_base_url'], 'http://127.0.0.1:11434')

    def test_altered_profiles_and_remote_urls_are_rejected(self):
        for key, value in [('verification_enabled', False), ('max_output_tokens', 1), ('version', 2)]:
            snapshot = local_profile(); snapshot[key] = value
            with self.assertRaises(ValueError): validate_snapshot(snapshot)
        for url in ['https://example.com/v1', 'http://localhost:11434/v1?key=private',
                    'http://user:pass@127.0.0.1', 'http://127.0.0.1:11434/other', 'http://127.0.0.1:bad']:
            with self.assertRaises(ValueError): loopback_url(url)

    def test_older_saved_profile_keeps_its_model_at_current_hardware_limits(self):
        snapshot = local_profile(FULL_LOCAL_PROFILE)
        snapshot.update(context_tokens=32768, max_output_tokens=8192)
        old_model = 'qwen3-vl:4b-instruct'
        for task in ('ocr', 'vision_grading'):
            snapshot['tasks'][task]['model'] = old_model
        response = {'model': old_model, 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        with profile_scope(snapshot), patch('services.inference_service._ollama_json', return_value=response) as send:
            complete(['Synthetic evidence', Image.new('RGB', (2, 2))], task='grading')
        request = send.call_args.kwargs['body']
        self.assertEqual(request['model'], old_model)
        self.assertEqual(request['options']['num_ctx'], VISION_NUM_CTX)
        self.assertNotEqual(local_profile(FULL_LOCAL_PROFILE)['tasks']['vision_grading']['model'], old_model)

    def test_legacy_hardware_settings_do_not_override_current_runtime_limits(self):
        snapshot = local_profile()
        snapshot.update(context_tokens=32768, max_output_tokens=8192, vision_num_ctx=16384,
                        text_num_ctx=8192, local_timeout_seconds=900, local_keep_alive='1m', image_max_side=2048)
        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        with profile_scope(snapshot), patch('services.inference_profiles.LOCAL_TIMEOUT_SECONDS', 67), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            complete('Synthetic evidence', task='grading')
        self.assertGreater(send.call_args.kwargs['timeout'], 0)
        self.assertLessEqual(send.call_args.kwargs['timeout'], 67)
        self.assertEqual(send.call_args.kwargs['body']['options']['num_ctx'], TEXT_NUM_CTX)

    def test_native_ollama_json_and_recorded_metadata(self):
        result = {'model': 'qwen3:4b-instruct', 'done': True, 'done_reason': 'stop',
            'message': {'content': '{"synthetic":true}'}, 'prompt_eval_count': 10, 'eval_count': 5}
        with profile_scope(local_profile()), patch('services.inference_service._ollama_json', return_value=result) as send:
            out = complete('Synthetic input', task='grading')
        self.assertEqual(out.text, '{"synthetic":true}')
        body = send.call_args.kwargs['body']
        self.assertEqual(body['options']['num_ctx'], TEXT_NUM_CTX)
        self.assertEqual(body['options']['num_predict'], TEXT_NUM_CTX // 4)
        self.assertEqual(body['keep_alive'], LOCAL_KEEP_ALIVE)
        self.assertFalse(body['truncate'])
        self.assertFalse(body['shift'])
        self.assertEqual(body['format'], 'json'); self.assertFalse(body['stream'])
        self.assertEqual(out.metadata['inference_profile'], LOCAL_PROFILE)
        self.assertEqual(out.metadata['prompt_tokens'], 10)

    def test_local_role_defaults_are_explicit_and_fixed(self):
        snapshot = local_profile(FULL_LOCAL_PROFILE)
        self.assertEqual(snapshot['tasks']['grading']['model'], 'qwen3:4b-instruct')
        self.assertEqual(snapshot['tasks']['vision_grading']['model'], 'qwen3-vl:2b-instruct')
        self.assertEqual((TEXT_NUM_CTX, VISION_NUM_CTX, LOCAL_TIMEOUT_SECONDS, LOCAL_KEEP_ALIVE, LOCAL_IMAGE_MAX_SIDE),
                         (6144, 6144, 180, '30m', 1024))

    def test_vision_images_are_downscaled_before_transport(self):
        from base64 import b64decode
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        with profile_scope(local_profile(VISION_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            complete(['Synthetic work', Image.new('RGB', (2000, 1000))], task='grading')
        body = send.call_args.kwargs['body']
        with Image.open(io.BytesIO(b64decode(body['messages'][0]['images'][0]))) as sent:
            self.assertEqual(max(sent.size), LOCAL_IMAGE_MAX_SIDE)
            self.assertAlmostEqual(sent.width / sent.height, 2.0, places=2)

    def test_local_timeout_message_names_model_context_and_elapsed(self):
        from services.inference_service import LocalInferenceError
        with profile_scope(local_profile()), \
                patch('services.inference_service._ollama_json', side_effect=TimeoutError):
            with self.assertRaises(LocalInferenceError) as error:
                complete('Synthetic grading package', task='grading')
        message = str(error.exception)
        self.assertIn(LOCAL_MODEL, message)
        self.assertIn(f'num_ctx={TEXT_NUM_CTX}', message)
        self.assertIn('timed out after', message)

    def test_invalid_context_config_is_rejected(self):
        from services.inference_profiles import _whole_env
        with patch.dict(os.environ, {'LOCAL_TEST_NUM_CTX': 'not-a-number'}):
            with self.assertRaises(ValueError):
                _whole_env('LOCAL_TEST_NUM_CTX', 2, minimum=1, maximum=10)

    def test_bad_local_hardware_setting_stops_readiness_and_generation_before_transport(self):
        from routers.inference_profiles import local_status
        from services.inference_service import LocalInferenceInputError

        with patch.dict(os.environ, {'LOCAL_VISION_NUM_CTX': 'invalid'}), \
                patch('routers.inference_profiles._ollama_json') as tags, \
                patch('services.inference_service._ollama_json') as send, \
                profile_scope(local_profile(FULL_LOCAL_PROFILE)):
            status = local_status()
            self.assertFalse(status['available'])
            self.assertIn('LOCAL_VISION_NUM_CTX', status['message'])
            with self.assertRaisesRegex(LocalInferenceInputError, 'LOCAL_VISION_NUM_CTX'):
                complete(['Synthetic evidence', Image.new('RGB', (2, 2))])
            tags.assert_not_called()
            send.assert_not_called()

    def test_context_rejection_does_not_repeat_the_same_request(self):
        from services.inference_service import LocalInferenceCapacityError

        rejection = HTTPError('http://127.0.0.1', 400, 'Bad request', {},
                              io.BytesIO(b'{"error":"the input length exceeds the context length"}'))
        with profile_scope(local_profile()), patch('services.inference_service._ollama_json', side_effect=rejection) as send:
            with self.assertRaisesRegex(LocalInferenceCapacityError, f'Ollama rejected the input at num_ctx={TEXT_NUM_CTX}'):
                complete('Synthetic grading package', task='grading')
        send.assert_called_once()

    def test_worker_chat_deadline_applies_to_streaming_and_nonstreaming_requests(self):
        from services.inference_service import _cancellable_ollama_chat

        async def exercise():
            async def waiting_server(request):
                await asyncio.Future()

            with patch('httpx.AsyncClient', side_effect=lambda **options: AsyncClient(
                    transport=MockTransport(waiting_server), **options)):
                for stream in (False, True):
                    with self.assertRaises(TimeoutError):
                        await asyncio.wait_for(_cancellable_ollama_chat(
                            'http://127.0.0.1/api/chat', {'stream': stream}, .01, check_interval=.003), 1)

        asyncio.run(exercise())

    def test_local_model_wait_counts_against_chat_deadline(self):
        from services.inference_service import _ollama_json

        with patch('services.inference_service.perf_counter', side_effect=[0, 0, 2]), \
                patch('services.inference_service._local_model_lock') as lock, \
                patch('services.inference_service._ollama_json_unlocked') as send:
            _ollama_json('/api/chat', timeout=5)
        lock.acquire.assert_called_once_with(timeout=.25)
        lock.release.assert_called_once()
        send.assert_called_once_with('/api/chat', body=None, timeout=3)

    def test_pausing_while_waiting_for_local_model_never_sends_evidence(self):
        from services.grading_control import GradingStopped, grading_checkpoint
        from services.inference_service import _ollama_json

        with patch('services.inference_service._local_model_lock') as lock, \
                patch('services.inference_service._ollama_json_unlocked') as send:
            def stop(**kwargs):
                if lock.acquire.called:
                    raise GradingStopped()

            lock.acquire.return_value = False
            token = grading_checkpoint.set(stop)
            try:
                with self.assertRaises(GradingStopped):
                    _ollama_json('/api/chat', timeout=5)
            finally:
                grading_checkpoint.reset(token)
            send.assert_not_called()
            lock.release.assert_not_called()

    def test_local_images_and_oversized_inputs_fail_before_transport(self):
        for contents in [['Synthetic evidence', Image.new('RGB', (2, 2))], 'x' * (4 * TEXT_NUM_CTX + 1)]:
            with profile_scope(local_profile()), patch('services.inference_service._ollama_json') as send, \
                    patch('services.inference_service.gemini_generate') as hosted:
                with self.assertRaises(ValueError): complete(contents)
                send.assert_not_called(); hosted.assert_not_called()

    def test_single_answer_recovery_bounds_local_vision_memory_without_truncation(self):
        from base64 import b64decode
        from services.page_recovery_service import extract_recovery_page

        source = io.BytesIO()
        Image.new('RGB', (1600, 2200)).save(source, format='PNG')
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': '{"segments": []}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            extract_recovery_page(source.getvalue(), ['3'])
            extract_recovery_page(source.getvalue(), ['3', '4'])

        single = send.call_args_list[0].kwargs['body']
        self.assertEqual(single['options']['num_ctx'], VISION_NUM_CTX)
        self.assertEqual(single['options']['num_predict'], 1024)
        self.assertFalse(single['truncate'])
        with Image.open(io.BytesIO(b64decode(single['messages'][0]['images'][0]))) as sent:
            self.assertLessEqual(sent.width, 1050)
            self.assertLessEqual(sent.height, 1480)
            self.assertAlmostEqual(sent.width / sent.height, 1600 / 2200, places=3)
        multiple = send.call_args_list[1].kwargs['body']
        self.assertEqual(multiple['options']['num_ctx'], VISION_NUM_CTX)

    def test_recovery_sends_only_pixels_in_the_drawn_box(self):
        from base64 import b64decode
        from schemas.ocr_evidence import NormalizedBoundingBox
        from services.page_recovery_service import extract_recovery_page

        source = io.BytesIO()
        image = Image.new('RGB', (100, 100), 'red')
        image.paste((0, 255, 0), (25, 50, 75, 75))
        image.save(source, format='PNG')
        box = NormalizedBoundingBox(x=.25, y=.5, width=.5, height=.25)
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': '{"question_number":"5","text":"synthetic answer"}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            result = extract_recovery_page(source.getvalue(), ['3'], bounding_box=box)

        message = send.call_args.kwargs['body']['messages'][0]
        self.assertEqual(len(message['images']), 1)
        with Image.open(io.BytesIO(b64decode(message['images'][0]))) as sent:
            self.assertEqual(sent.size, (50, 25))
            self.assertEqual(sent.getcolors(), [(1250, (0, 255, 0))])
        self.assertEqual(result.segments[0].question_number, '3')

    def test_vision_profile_sends_images_for_grading_and_verification_to_pinned_ollama(self):
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        snapshot = local_profile(VISION_PROFILE)
        self.assertEqual(snapshot['tasks']['ocr']['provider'], 'gemini')
        self.assertEqual(snapshot['tasks']['setup'], local_profile()['tasks']['setup'])
        with profile_scope(snapshot), patch.dict(os.environ, {'LOCAL_AI_BASE_URL': 'http://localhost:9999/v1'}), \
                patch('services.inference_service.urllib.request.build_opener') as make_opener, \
                patch('services.inference_service.gemini_generate') as hosted:
            send = make_opener.return_value.open
            for task in ('grading', 'verification'):
                send.return_value = io.BytesIO(json.dumps(response).encode())
                out = complete(['Synthetic rubric', Image.new('RGB', (2, 2))], task=task)
                request = send.call_args.args[0]
                body = json.loads(request.data)
                self.assertEqual(request.full_url, 'http://127.0.0.1:11434/api/chat')
                self.assertEqual(body['model'], VISION_MODEL)
                self.assertTrue(body['messages'][0]['images'][0].startswith('iVBORw0KGgo'))
                self.assertEqual(body['options']['num_ctx'], VISION_NUM_CTX)
                self.assertEqual(body['options']['num_predict'], VISION_NUM_CTX // 4)
                self.assertFalse(body['truncate'])
                self.assertFalse(body['shift'])
                self.assertEqual(out.metadata['image_count'], 1)
                self.assertEqual(out.metadata['context_tokens'], body['options']['num_ctx'])
                self.assertEqual(out.metadata['inference_profile'], VISION_PROFILE)
            # This fits in tokens, but its byte length exceeded the old guard.
            long_prompt = 'Approved criterion and synthetic evidence.\n' * 750
            for task in ('grading', 'verification'):
                send.return_value = io.BytesIO(json.dumps(response).encode())
                complete([long_prompt, Image.new('RGB', (2, 2))], task=task)
                body = json.loads(send.call_args.args[0].data)
                self.assertEqual(body['options']['num_ctx'], VISION_NUM_CTX)
                self.assertEqual(body['messages'][0]['content'], long_prompt)
                self.assertEqual(len(body['messages'][0]['images']), 1)
                self.assertFalse(body['truncate'])
                self.assertFalse(body['shift'])
            hosted.assert_not_called()

    def test_vision_verifier_schema_limits_output_to_the_criteria_being_checked(self):
        from services.grading_service import GradingResult, _assessment_completion
        from services.verification_agent import verify

        def response(content):
            return {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': json.dumps(content)}}

        image = Image.new('RGB', (2, 2))
        with profile_scope(local_profile(VISION_PROFILE)), \
                patch('services.inference_service._ollama_json') as send:
            send.return_value = response({})
            _assessment_completion(['Synthetic question', image], ['custom_instructions'])
            expected = GradingResult.model_json_schema()
            expected['$defs']['CriterionScore']['properties']['policy_applied']['items']['enum'] = ['custom_instructions']
            self.assertEqual(send.call_args.kwargs['body']['format'], expected)
            send.return_value = response(local_verification_response('method'))
            verify({}, {'criteria_scores': [{'criterion_id': 'method', 'points_earned': 0, 'max_points': 1}]}, [image])
            schema = send.call_args.kwargs['body']['format']
            self.assertEqual(schema['properties']['criteria']['required'], ['method'])
            self.assertFalse(schema['properties']['criteria']['additionalProperties'])
            self.assertEqual(schema['properties']['criteria']['properties']['method']['required'],
                             ['verdict', 'explanation', 'decision_check'])
            self.assertEqual(schema['properties']['summary']['maxLength'], 320)

    def test_native_verifier_compacts_instructions_and_preserves_page_crop_and_package(self):
        from services.grading_policy_checks import policy_arithmetic_audit
        from services.verification_agent import LOCAL_VERIFICATION_PROMPT, LOCAL_VERIFICATION_PROMPT_VERSION, verify

        package = {'rubric': {'criteria': [{'id': 'method', 'points': 1}]}, 'policy': {}, 'student_evidence': [
            {'id': 'student:page:1', 'kind': 'student_image'},
            {'id': 'student:page:2', 'kind': 'student_image', 'image_role': 'instructor_selected_region'},
            {'id': 'student:segment:1', 'kind': 'ocr_segment', 'text': 'Instructor-confirmed work'},
        ]}
        candidate = {'criteria_scores': [{'criterion_id': 'method', 'points_earned': 1, 'max_points': 1,
                     'evidence_refs': ['student:page:2']}], 'feedback': 'Synthetic work'}
        response = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': json.dumps(local_verification_response('method'))}}
        images = [Image.new('RGB', (54, 70)), Image.new('RGB', (25, 16))]
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            result = verify(package, candidate, images)
        body = send.call_args.kwargs['body']
        prompt, payload = body['messages'][0]['content'].split('\nPACKAGE AND CANDIDATE (UNTRUSTED JSON DATA):\n')
        self.assertEqual(prompt, LOCAL_VERIFICATION_PROMPT)
        self.assertEqual(json.loads(payload), {'package': package, 'candidate': candidate,
                         'policy_arithmetic_audit': policy_arithmetic_audit(package, candidate)})
        self.assertEqual(len(body['messages'][0]['images']), 2)
        self.assertFalse(body['truncate'])
        self.assertFalse(body['shift'])
        self.assertEqual(result['prompt_version'], LOCAL_VERIFICATION_PROMPT_VERSION)

    def test_text_verifier_sends_keyed_schema_and_rejects_wrong_field(self):
        from services.verification_agent import verify
        from services.grading_errors import GradingResponseValidationError

        valid = local_verification_response('method', 'result')
        invalid = deepcopy(valid)
        item = invalid['criteria']['method']
        item['independent_decision_check'] = item.pop('decision_check')
        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'stop'}
        candidate = {'criteria_scores': [{'criterion_id': cid, 'points_earned': 0, 'max_points': 1}
                                         for cid in ('method', 'result')]}
        responses = [{**response, 'message': {'content': json.dumps(payload)}} for payload in (invalid, valid)]
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=responses) as send:
            result = verify({}, candidate)
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            schema = call.kwargs['body']['format']
            self.assertEqual(schema['properties']['criteria']['required'], ['method', 'result'])
        self.assertEqual(result['status'], 'needs_review')
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=responses[0]):
            with self.assertRaises(GradingResponseValidationError):
                verify({}, candidate)

    def test_text_assessment_sends_policy_citation_constraints_to_ollama(self):
        from services.grading_service import _assessment_completion

        response = {'model': 'qwen3:4b-instruct', 'done': True, 'done_reason': 'stop',
                    'message': {'content': '{}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            _assessment_completion('Synthetic question', ['units_policy'])
            schema = send.call_args.kwargs['body']['format']
            policy = schema['$defs']['CriterionScore']['properties']['policy_applied']
            self.assertEqual(policy['items']['enum'], ['units_policy'])

            _assessment_completion('Synthetic question without policy fields', [])
            schema = send.call_args.kwargs['body']['format']
            policy = schema['$defs']['CriterionScore']['properties']['policy_applied']
            self.assertEqual(policy['maxItems'], 0)

    def test_native_assessment_bounds_criterion_output_and_keeps_original_evidence(self):
        from services.grading_service import GRADING_PROMPT, LOCAL_GRADING_PROMPT, LOCAL_GRADING_PROMPT_VERSION, _assessment_completion

        page = Image.new('RGB', (2, 2))
        complete = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': '{}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=complete) as send:
            evidence = '\nGRADING PACKAGE JSON:\n{"student_evidence":["Original work"]}'
            result = _assessment_completion([GRADING_PROMPT + evidence, page], ['units_policy'],
                criterion_ids=('result', 'units', 'method', 'substitution'),
                tracked_evidence_refs=('student:segment:1', 'student:page:1'))
        body = send.call_args.kwargs['body']
        schema = body['format']
        self.assertEqual(schema['properties']['criteria_scores']['minItems'], 4)
        self.assertEqual(schema['properties']['criteria_scores']['maxItems'], 4)
        fields = schema['$defs']['CriterionScore']['properties']
        self.assertEqual(fields['criterion_id']['enum'], ['method', 'result', 'substitution', 'units'])
        self.assertEqual(fields['policy_applied']['items']['enum'], ['units_policy'])
        self.assertIn('evidence_refs', schema['$defs']['CriterionScore']['required'])
        self.assertEqual(fields['evidence_refs']['minItems'], 1)
        self.assertEqual(fields['evidence_refs']['items']['enum'], ['student:segment:1', 'student:page:1'])
        self.assertLess(fields['feedback']['maxLength'], 250)
        self.assertEqual(body['messages'][0]['content'], LOCAL_GRADING_PROMPT + evidence)
        self.assertLess(len(LOCAL_GRADING_PROMPT), len(GRADING_PROMPT) // 2)
        self.assertEqual(result.metadata['prompt_version'], LOCAL_GRADING_PROMPT_VERSION)
        self.assertEqual(len(body['messages'][0]['images']), 1)
        self.assertEqual(body['options']['num_predict'], VISION_NUM_CTX // 4)
        self.assertFalse(body['truncate'])
        self.assertFalse(body['shift'])

    def test_native_exact_assessment_uses_one_slot_and_exact_marks_per_criterion(self):
        from services.grading_service import (GRADING_PROMPT, LOCAL_INVERSE_EXPLANATION_GUIDANCE,
                                              LOCAL_INVERSE_GRADING_PROMPT_VERSION, _assessment_completion,
                                              _parse_assessment_result)

        rubric={'max_score':3,'scoring_contract':'exact','criteria':[
            {'id':'formula','points':1,'scoring_type':'binary'},
            {'id':'work','points':2,'scoring_type':'scaled','performance_levels':[{'points_earned':0},
                {'points_earned':.5},{'points_earned':2}]}]}
        assessment={'feedback':'Synthetic','llm_confidence':75,
            'criteria_scores':{'formula':{'points_earned':1,'feedback':'Used formula.'},
                               'work':{'points_earned':.5,'feedback':'Partial work.'}}}
        response={'model':LOCAL_MODEL,'done':True,'done_reason':'stop','message':{'content':json.dumps(assessment)}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json',return_value=response) as send:
            completion=_assessment_completion(GRADING_PROMPT+'\nOriginal work',[],criterion_ids=('formula','work'),
                                              exact_rubric=rubric, criterion_references={'formula': ['key:1'], 'work': []})
        fields=send.call_args.kwargs['body']['format']['properties']
        self.assertNotIn('score', fields)
        schema=fields['criteria_scores']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['required'],['formula','work'])
        self.assertEqual(schema['properties']['formula']['properties']['points_earned']['enum'],[0,1])
        self.assertEqual(schema['properties']['work']['properties']['points_earned']['enum'],[0,.5,2])
        self.assertEqual(schema['properties']['formula']['properties']['reference_refs']['items']['enum'], ['key:1'])
        self.assertEqual(schema['properties']['work']['properties']['reference_refs']['maxItems'], 0)
        self.assertEqual(schema['properties']['work']['properties']['uncertainties']['maxItems'], 2)
        self.assertNotIn('max_points', schema['properties']['formula']['properties'])
        parsed=_parse_assessment_result(json.loads(completion.text),completion.metadata,rubric)
        self.assertEqual([(criterion.criterion_id,criterion.points_earned) for criterion in parsed.criteria_scores],
                         [('formula',1),('work',.5)])
        self.assertEqual(assessment['criteria_scores']['formula']['points_earned'],1)
        self.assertNotIn(LOCAL_INVERSE_EXPLANATION_GUIDANCE, send.call_args.kwargs['body']['messages'][0]['content'])
        rubric['criteria'][1]['description'] = 'Explain the inverse relationship between the quantities.'
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send:
            completion = _assessment_completion(GRADING_PROMPT + '\nOriginal work', [],
                                                criterion_ids=('formula', 'work'), exact_rubric=rubric)
        self.assertEqual(completion.metadata['prompt_version'], LOCAL_INVERSE_GRADING_PROMPT_VERSION)
        self.assertIn(LOCAL_INVERSE_EXPLANATION_GUIDANCE, send.call_args.kwargs['body']['messages'][0]['content'])
        self.assertEqual(_parse_assessment_result(json.loads(completion.text), completion.metadata, rubric).score, 1.5)

    def test_incomplete_mismatched_and_tool_responses_do_not_fallback(self):
        base = {'model': 'qwen3:4b-instruct', 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        failures = [{**base, 'model': 'other'}, {**base, 'done': False}, {**base, 'done_reason': 'length'},
            {**base, 'message': {'content': '{}', 'tool_calls': [{'name': 'not-allowed'}]}},
            {**base, 'message': {'content': ''}}]
        for result in failures:
            with profile_scope(local_profile()), patch('services.inference_service._ollama_json', return_value=result), \
                    patch('services.inference_service.gemini_generate') as hosted:
                with self.assertRaises(OpenRouterError): complete('Synthetic')
                hosted.assert_not_called()

    def test_inverse_explanation_guard_keeps_result_credit_and_accepts_equation_evidence(self):
        from services.grading_service import GradingResult, _check_constant_force_explanation

        rubric = {'max_score': 3, 'scoring_contract': 'exact', 'criteria': [
            {'id': 'result', 'points': 2, 'scoring_type': 'binary'},
            {'id': 'reason', 'points': 1, 'scoring_type': 'binary',
             'description': 'Explain the inverse relationship between mass and acceleration at constant force.'},
        ]}
        scores = [{'criterion_id': cid, 'max_points': points, 'points_earned': points, 'feedback': 'Proposed'}
                  for cid, points in [('result', 2), ('reason', 1)]]
        for answer, expected in [
            ('يصبح التسارع نصف قيمته لأن القوة ثابتة.', 2),
            ('Acceleration halves because the force is fixed.', 2),
            ('القوة ثابتة. في العلاقة a = F/m، يصبح التسارع نصف قيمته.', 3),
            ('The force stays constant, so doubling the denominator halves the result.', 3),
        ]:
            with self.subTest(answer=answer):
                result = GradingResult(score=3, max_score=3, feedback='Proposed', reasoning='Proposed',
                                       criteria_scores=scores, llm_confidence=75)
                adjusted, audit = _check_constant_force_explanation(result, rubric, {'student_evidence': [
                    {'kind': 'combined_ocr', 'text': answer}, {'kind': 'ocr_segment', 'text': answer},
                ]})
                self.assertEqual(adjusted.score, expected)
                self.assertEqual(adjusted.criteria_scores[0].points_earned, 2)
                self.assertEqual(bool(audit), expected == 2)

    def test_ollama_distinguishes_context_exhaustion_from_the_output_cap(self):
        from services.inference_service import LocalInferenceCapacityError

        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'length',
                    'message': {'content': '{}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json') as send:
            send.return_value = {**response, 'prompt_eval_count': TEXT_NUM_CTX - 295, 'eval_count': 295}
            with self.assertRaisesRegex(LocalInferenceCapacityError, 'filled Ollama'):
                complete('Synthetic', task='grading')
            send.assert_called_once()
            self.assertFalse(send.call_args.kwargs['body']['truncate'])
            self.assertFalse(send.call_args.kwargs['body']['shift'])
            send.reset_mock()
            send.return_value = {**response, 'eval_count': TEXT_NUM_CTX // 4}
            with self.assertRaisesRegex(LocalInferenceCapacityError, 'reached the output limit'):
                complete('Synthetic', task='grading')
            send.assert_called_once()

    def test_ollama_repetitive_output_reaches_capacity_recovery(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from services.inference_service import LocalInferenceCapacityError

        error = HTTPError('http://127.0.0.1/api/chat', 500, 'failed', {},
                          BytesIO(b'{"error":"prediction aborted, token repeat limit reached"}'))
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=error) as send:
            with self.assertRaisesRegex(LocalInferenceCapacityError, 'repetitive response'):
                complete(['Synthetic scan', Image.new('RGB', (12, 12))], task='ocr', response_schema={})
        send.assert_called_once()

    def test_ollama_retries_output_cap_once_with_identical_evidence_and_context(self):
        first_limit = VISION_NUM_CTX // 4
        prompt_tokens = VISION_NUM_CTX - first_limit - 100
        truncated = {'model': VISION_MODEL, 'done': True, 'done_reason': 'length',
                     'message': {'content': 'discard me'}, 'prompt_eval_count': prompt_tokens, 'eval_count': first_limit}
        finished = {**truncated, 'done_reason': 'stop', 'message': {'content': '{}'}, 'eval_count': first_limit + 25}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=[truncated, finished]) as send:
            result = complete(['Original evidence', Image.new('RGB', (12, 12))], task='verification')
        first, second = [call.kwargs for call in send.call_args_list]
        self.assertEqual(second['body'], {**first['body'], 'options': {**first['body']['options'],
                         'num_predict': first_limit + 100}})
        self.assertLessEqual(second['timeout'], first['timeout'])
        self.assertEqual(result.text, '{}')
        self.assertEqual(result.metadata['capacity_retry']['initial_output_limit'], first_limit)

    def test_ollama_rejects_a_second_truncation_without_a_third_call(self):
        from services.inference_service import LocalInferenceCapacityError

        cap = TEXT_NUM_CTX // 4
        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'length',
                    'message': {'content': '{}'}, 'prompt_eval_count': 200, 'eval_count': cap}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=[response, {**response, 'eval_count': cap * 2}]) as send:
            with self.assertRaises(LocalInferenceCapacityError):
                complete('Synthetic', task='grading')
        self.assertEqual(send.call_count, 2)

    def test_ollama_retry_timeout_remains_a_capacity_failure(self):
        from services.inference_service import LocalInferenceCapacityError, LocalInferenceError

        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'length',
                    'message': {'content': '{}'}, 'prompt_eval_count': 200, 'eval_count': TEXT_NUM_CTX // 4}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=[response, TimeoutError]) as send:
            with self.assertRaises(LocalInferenceCapacityError):
                complete('Synthetic', task='grading')
            self.assertEqual(send.call_count, 2)
            send.side_effect = TimeoutError
            with self.assertRaises(LocalInferenceError) as caught:
                complete('Synthetic', task='grading')
            self.assertNotIsInstance(caught.exception, LocalInferenceCapacityError)

    def test_setup_images_use_explicit_gemini_reader_but_text_uses_local(self):
        image = Image.new('RGB', (2, 2))
        with profile_scope(local_profile()), patch('services.inference_service.gemini_generate', return_value='{}') as reader, \
                patch('services.inference_service._ollama_completion', return_value=FreeCompletion('{}', {})) as local:
            generate_setup(['Read a synthetic setup page', image], json_mode=True)
            self.assertIs(reader.call_args.args[0][1], image)
            local.assert_not_called()
            generate_setup('Draft a rubric from synthetic checked text', json_mode=True)
            local.assert_called_once()

    def test_exact_rubric_drafting_sends_the_scoring_schema_to_text_qwen(self):
        from services.rubric_service import suggest_rubric

        response = {'model': LOCAL_MODEL, 'done': True, 'done_reason': 'stop',
                    'message': {'content': json.dumps({'criteria': [
                        {'title': 'Method', 'description': 'Shows the force-distance product.', 'points': 2},
                    ]})}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', return_value=response) as send, \
                patch('services.inference_service.gemini_generate') as gemini, \
                patch('services.inference_service.complete_routed') as hosted:
            rubric = suggest_rubric('Calculate work.', 'Physics', 2, 'en',
                                    answer_key='W = Fd', exact_scoring=True)
        body = send.call_args.kwargs['body']
        self.assertEqual(body['model'], LOCAL_MODEL)
        self.assertEqual(body['format']['required'], ['criteria'])
        self.assertEqual(body['format']['properties']['criteria']['items']['required'],
                         ['title', 'description', 'points'])
        self.assertEqual(rubric.criteria[0].scoring_type, 'binary')
        self.assertEqual(rubric.max_score, 2)
        gemini.assert_not_called()
        hosted.assert_not_called()

    def test_fully_local_profile_routes_all_tasks_without_hosted_calls(self):
        def response(path, body, timeout):
            return {'model': body['model'], 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}

        image = Image.new('RGB', (2, 2))
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=response) as send, \
                patch('services.inference_service.gemini_generate') as gemini, \
                patch('services.inference_service.complete_routed') as hosted:
            for task, contents, expected in (
                ('ocr', ['Read the page', image], VISION_MODEL), ('setup', 'Synthetic guide', LOCAL_MODEL),
                ('grading', 'Synthetic transcription', LOCAL_MODEL), ('grading', ['Synthetic work', image], VISION_MODEL),
                ('verification', 'Synthetic transcription', LOCAL_MODEL), ('verification', ['Synthetic work', image], VISION_MODEL),
            ):
                self.assertEqual(complete(contents, task=task).metadata['model'], expected)
            generate_setup(['Synthetic page', image], json_mode=True)
            self.assertEqual(send.call_args.kwargs['body']['model'], VISION_MODEL)
            gemini.assert_not_called(); hosted.assert_not_called()

    def test_vision_cuda_crash_tries_cpu_once_with_identical_evidence(self):
        err = HTTPError('http://127.0.0.1:11434/api/chat', 500, 'runner failed', {},
                        io.BytesIO(b'{"error":"llama-server process has terminated: exit status 0xc0000409"}'))
        result = {'model': VISION_MODEL, 'done': True, 'done_reason': 'stop', 'message': {'content': '{}'}}
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.inference_service._ollama_json', side_effect=[err, result, result]) as send:
            evidence = ['Synthetic evidence', Image.new('RGB', (2, 2))]
            self.assertTrue(complete(evidence, task='ocr').metadata['cpu_vision'])
            complete(evidence, task='verification')
        first, second, third = (call.kwargs['body'] for call in send.call_args_list)
        self.assertNotIn('num_gpu', first['options'])
        self.assertEqual(second['options']['num_gpu'], 0)
        self.assertEqual(third['options']['num_gpu'], 0)
        self.assertEqual(first['messages'], second['messages'])

    def test_local_status_checks_tags_without_inference(self):
        from routers.inference_profiles import local_status
        with patch('routers.inference_profiles._ollama_json', return_value={'models': [{'name': LOCAL_MODEL}, {'name': VISION_MODEL}]}) as read:
            result = local_status()
        self.assertTrue(result['available']); self.assertFalse(result['inference_started'])
        read.assert_called_once_with('/api/tags')
        with patch('routers.inference_profiles._ollama_json', side_effect=RuntimeError('private diagnostics')):
            failure = local_status()
        self.assertFalse(failure['available']); self.assertNotIn('private diagnostics', failure['message'])

    def test_http_profiles_are_authenticated_and_unknown_profiles_rejected(self):
        from routers.inference_profiles import router
        from services.auth_dependencies import require_instructor
        from fastapi import HTTPException
        app = FastAPI(); install_profile_middleware(app); app.include_router(router)
        def denied(): raise HTTPException(401, 'Sign in')
        async def exercise():
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                app.dependency_overrides[require_instructor] = denied
                self.assertEqual((await client.get('/api/inference-profiles')).status_code, 401)
                app.dependency_overrides[require_instructor] = lambda: SimpleNamespace(id='teacher', institution_id='i')
                response = await client.get('/api/inference-profiles', headers={'X-Misra-Inference-Profile': FULL_LOCAL_PROFILE})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['selected_profile'], FULL_LOCAL_PROFILE)
                catalog = {item['id']: item for item in response.json()['profiles']}
                self.assertEqual(catalog['configured']['tasks']['grading']['provider'], 'gemini')
                self.assertEqual(set(catalog), {FULL_LOCAL_PROFILE, 'configured'})
                self.assertEqual(catalog[FULL_LOCAL_PROFILE]['tasks']['vision_grading']['model'], VISION_MODEL)
                with patch('routers.inference_profiles._ollama_json', return_value={'models': [{'name': VISION_MODEL}, {'name': LOCAL_MODEL}]}):
                    status = await client.get('/api/inference-profiles/local-status', params={'profile_id': VISION_PROFILE})
                self.assertEqual(status.status_code, 200)
                self.assertIn(VISION_MODEL, status.json()['models'])
                self.assertTrue(status.json()['available'])
                self.assertEqual((await client.get('/api/inference-profiles', headers={'X-Misra-Inference-Profile': 'arbitrary'})).status_code, 422)
        asyncio.run(exercise())

    def test_invalid_local_configuration_does_not_block_authentication(self):
        app = FastAPI(); install_profile_middleware(app)
        @app.get('/api/auth/synthetic')
        def authentication(): return {'ok': True}
        async def exercise():
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                with patch.dict(os.environ, {'LOCAL_AI_BASE_URL': 'https://remote.invalid'}):
                    response = await client.get('/api/auth/synthetic', headers={'X-Misra-Inference-Profile': LOCAL_PROFILE})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {'ok': True})
        asyncio.run(exercise())


class ProfilePersistenceTests(unittest.TestCase):
    # Reuse the isolated, synthetic grading package database and proposal fixture.
    from tests.test_native_pipeline import NativePipelineTests as _fixture
    setUp = _fixture.setUp
    tearDown = _fixture.tearDown
    result = _fixture.result

    def test_inverse_explanation_adjustment_is_audited_before_verification(self):
        from models import AnswerSource, GradingRun, RubricVersion
        from services.grading_service import LOCAL_INVERSE_GRADING_PROMPT_VERSION, process_grading

        text = 'يصبح التسارع نصف قيمته لأن القوة ثابتة.'
        rubric = {'max_score': 3, 'scoring_contract': 'exact', 'reference_context': 'At constant force, a = F/m.',
                  'criteria': [
                      {'id': 'result', 'title': 'Result', 'description': 'States that acceleration halves.',
                       'points': 2, 'scoring_type': 'binary', 'partial_credit_allowed': False},
                      {'id': 'reason', 'title': 'Reason', 'description': 'Explains the inverse relationship between mass and acceleration.',
                       'points': 1, 'scoring_type': 'binary', 'partial_credit_allowed': False},
                  ]}
        self.q.max_score = 3
        self.q.rubric_json = rubric
        self.db.query(RubricVersion).one().rubric_json = rubric
        self.answer.raw_ocr_text = text
        self.db.query(AnswerSource).one().extracted_text = text
        self.db.commit()
        item = {'feedback': 'Model thought the criterion was met.', 'evidence_refs': ['student:segment:1'],
                'reference_refs': ['instructor:answer_key']}
        response = {'feedback': 'Proposed', 'llm_confidence': 95,
                    'criteria_scores': {'reason': {**item, 'points_earned': 1},
                                        'result': {**item, 'points_earned': 2}}}
        completion = FreeCompletion(json.dumps(response), {'model': LOCAL_MODEL, 'provider': 'local',
                                                           'prompt_version': LOCAL_INVERSE_GRADING_PROMPT_VERSION})
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.grading_service._assessment_completion', return_value=completion), \
                patch('services.verification_agent.verify', return_value={
                    'status': 'needs_review', 'summary': 'Inspect the original.', 'criteria': []}) as verifier:
            process_grading('a', self.db)
        run = self.db.query(GradingRun).one()
        self.assertEqual(run.score, 2)
        self.assertTrue(run.needs_review)
        self.assertEqual(verifier.call_args.args[1]['score'], 2)
        self.assertEqual(run.response_json['original_model_response']['attempts'][0], response)
        self.assertIsNone(run.response_json['score_aggregation']['model_reported_total'])
        adjustment, = run.response_json['score_aggregation']['evidence_adjustments']
        self.assertEqual((adjustment['criterion_id'], adjustment['original_points'], adjustment['applied_points']),
                         ('reason', 1, 0))

    def test_failed_text_only_image_job_requires_fresh_grading(self):
        from models import ProcessingJob
        from services.job_queue_service import retry_processing_job
        job = ProcessingJob(id='text-only-image-error', institution_id='i', requested_by='teacher',
                            submission_id='s', status='failed', job_type='grade_submission', error_message=TEXT_ONLY_IMAGE_ERROR)
        self.db.add(job); self.db.commit()
        with patch('services.job_queue_service.dispatch_processing_job') as dispatch:
            with self.assertRaisesRegex(ValueError, 'Continue with current AI setup'):
                retry_processing_job(job, self.db)
        self.assertEqual(job.status, 'failed')
        dispatch.assert_not_called()

    def test_invalid_saved_profile_exhausts_retry_without_inference(self):
        from models import ProcessingJob
        from services.job_execution_service import execute_processing_job
        snapshot = local_profile(); snapshot['verification_enabled'] = False
        job = ProcessingJob(id='invalid-profile', institution_id='i', requested_by='teacher',
            job_type='grade_submission', submission_id='s', status='queued', attempt_count=0,
            max_attempts=1, progress_total=1, payload={'_inference_profile': snapshot})
        self.db.add(job); self.db.commit()
        with patch('services.job_execution_service.SessionLocal', return_value=self.db), \
                patch('services.job_execution_service._grade_submission') as grade:
            with self.assertRaisesRegex(ValueError, 'altered saved inference profile'):
                execute_processing_job('invalid-profile')
            grade.assert_not_called()
        saved = self.db.get(ProcessingJob, 'invalid-profile')
        self.assertEqual(saved.status, 'failed'); self.assertEqual(saved.attempt_count, 1)
        self.assertIsNone(active_profile())

    def test_profile_jobs_use_versioned_entrypoint_and_old_workers_fail_closed(self):
        from models import ProcessingJob
        from services.inference_profiles import execute_profile_job
        from services.job_queue_service import dispatch_processing_job
        job = ProcessingJob(id='old-worker-profile', institution_id='i', requested_by='teacher',
            job_type='grade_submission', submission_id='s', status='queued', max_attempts=1,
            payload={'_inference_profile': local_profile()})
        self.db.add(job); self.db.commit()
        with patch('services.job_queue_service.queue_for') as queue:
            queue.return_value.enqueue.return_value = SimpleNamespace(id='synthetic-rq')
            dispatch_processing_job(job, self.db)
            self.assertEqual(queue.return_value.enqueue.call_args.args[0], 'services.inference_profiles.execute_profile_job')
        with patch('services.grading_service.PROFILE_SUPPORT_VERSION', 0), \
                patch('database.SessionLocal', return_value=self.db), \
                patch('services.job_execution_service.execute_processing_job') as grade:
            with self.assertRaisesRegex(ValueError, 'Worker restart required'):
                execute_profile_job('old-worker-profile')
            grade.assert_not_called()
        saved = self.db.get(ProcessingJob, 'old-worker-profile')
        self.assertEqual(saved.status, 'failed')
        self.assertIn('No inference was started', saved.error_message)

    def test_queued_profile_persists_and_repeated_acceptance_keeps_original(self):
        from services.job_queue_service import create_processing_job
        with profile_scope(local_profile(VISION_PROFILE)), patch('services.job_queue_service.dispatch_processing_job'):
            job, created = create_processing_job(self.db, institution_id='i', requested_by='teacher',
                job_type='grade_submission', submission_id='s', payload={'mode': 'text_only'})
        snapshot = deepcopy(job.payload)
        self.assertTrue(created); self.assertEqual(snapshot['_inference_profile']['id'], VISION_PROFILE)
        with profile_scope(None), patch('services.job_queue_service.dispatch_processing_job'):
            existing, created = create_processing_job(self.db, institution_id='i', requested_by='teacher',
                job_type='grade_submission', submission_id='s', payload={'mode': 'image_text'})
        self.assertFalse(created); self.assertEqual(existing.id, job.id)
        self.assertEqual(existing.payload, snapshot)

    def test_worker_reloads_snapshot_and_resets_profile(self):
        from models import ProcessingJob
        from services.job_execution_service import execute_processing_job
        job = ProcessingJob(id='profile-job', institution_id='i', requested_by='teacher',
            job_type='grade_submission', submission_id='s', status='queued', attempt_count=0,
            max_attempts=1, progress_total=1, payload={'mode': 'text_only', '_inference_profile': local_profile()})
        self.db.add(job); self.db.commit()
        def check(*args):
            self.assertEqual(configuration('grading')['provider'], 'local')
            self.assertTrue(verification_enabled())
        with patch('services.job_execution_service.SessionLocal', return_value=self.db), \
                patch('services.job_execution_service._grade_submission', side_effect=check) as grade:
            execute_processing_job(job.id)
        grade.assert_called_once(); self.assertIsNone(active_profile())

    def test_grading_uses_local_and_verifier_even_when_process_verifier_disabled(self):
        from models import GradingRun
        from services.grading_service import process_grading
        result = self.result(evidence_refs=['student:segment:1'], reference_refs=['instructor:answer_key'])
        verifier = local_verification_response('logic')
        verifier['criteria']['logic']['verdict'] = 'supported'
        with profile_scope(local_profile()), patch('services.inference_service._ollama_completion', side_effect=[
            FreeCompletion(json.dumps(result), {'provider': 'local', 'model': 'qwen3:4b-instruct'}),
            FreeCompletion(json.dumps(verifier), {'provider': 'local', 'model': 'qwen3:4b-instruct'})]) as local, \
                patch('services.grading_service.generate') as hosted:
            process_grading('a', self.db)
        self.assertEqual(local.call_count, 2); hosted.assert_not_called()
        saved = self.db.query(GradingRun).one().response_json
        self.assertEqual(saved['verification']['inference']['model'], 'qwen3:4b-instruct')
        self.assertTrue(self.answer.needs_review)
        self.assertIn('local_model_evaluation_pending', saved['review_policy']['reasons'])

    def test_verifier_capacity_keeps_only_the_validated_proposal_pending_review(self):
        from models import GradingRun
        from services.grading_service import process_grading
        from services.inference_service import LocalInferenceCapacityError

        result = self.result(evidence_refs=['student:segment:1'], reference_refs=['instructor:answer_key'])
        limit = LocalInferenceCapacityError('Synthetic context limit')
        with profile_scope(local_profile()), patch('services.inference_service._ollama_completion', side_effect=[
            FreeCompletion(json.dumps(result), {'provider': 'local', 'model': LOCAL_MODEL}), limit]) as local, \
                patch('services.source_consultation_service.consult_sources') as consult:
            process_grading('a', self.db)
        self.assertEqual(local.call_count, 2)
        consult.assert_not_called()
        saved = self.db.query(GradingRun).one()
        self.assertEqual(saved.score, 2)
        self.assertTrue(saved.needs_review)
        self.assertEqual(self.answer.review_status, 'pending')
        self.assertEqual(saved.response_json['verification']['status'], 'unavailable')
        self.assertEqual(saved.response_json['verification']['reason'], 'ollama_capacity')
        self.assertIn('verification_unavailable', saved.response_json['review_policy']['hard_gate_reasons'])

    def test_visual_grading_fails_without_saving_or_discarding_images(self):
        from models import GradingRun
        from services.grading_service import process_grading
        with profile_scope(local_profile()), patch('services.grading_service._load_answer_source_images',
            return_value=([Image.new('RGB', (2, 2))], [0])), patch('services.inference_service._ollama_json') as send:
            with self.assertRaisesRegex(ValueError, 'Required images cannot be omitted'):
                process_grading('a', self.db, mode='image_text')
        send.assert_not_called(); self.assertEqual(self.db.query(GradingRun).count(), 0)
        self.assertIsNone(self.answer.score)

    def test_fully_local_image_and_text_grading_saves_a_vision_proposal_and_verification(self):
        from models import GradingRun
        from services.grading_service import process_grading

        proposal = self.result(evidence_refs=['student:page:1'], reference_refs=['instructor:answer_key'])
        verifier = local_verification_response('logic')
        verifier['criteria']['logic']['verdict'] = 'supported'
        responses = [{'model': VISION_MODEL, 'done': True, 'done_reason': 'stop',
                      'message': {'content': json.dumps(item)}} for item in (proposal, verifier)]
        image = Image.new('RGB', (2, 2))
        with profile_scope(local_profile(FULL_LOCAL_PROFILE)), \
                patch('services.grading_service._load_answer_source_images', return_value=([image], [0])), \
                patch('services.inference_service._ollama_json', side_effect=responses) as send, \
                patch('services.inference_service.complete_routed') as hosted:
            answer = process_grading('a', self.db, mode='image_text')
        grading, verification = [call.kwargs['body'] for call in send.call_args_list]
        self.assertEqual((grading['model'], verification['model']), (VISION_MODEL, VISION_MODEL))
        self.assertEqual(grading['messages'][0]['images'], verification['messages'][0]['images'])
        self.assertEqual(len(grading['messages'][0]['images']), 1)
        self.assertEqual(answer.score, 2)
        self.assertEqual(self.db.query(GradingRun).one().mode, 'image_text')
        hosted.assert_not_called()
