"""Run or validate the preregistered single-call, checked-text baseline."""

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.client import IncompleteRead
import json
import os
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from study_io import (EVAL, EXPORT_FIELDS, PROMPT, PROTOCOL, export_row, frozen_cases,
                      new_private_output, read_json, registered_commit, sha256, write_json)


PROVIDERS = {
    'openai': ('https://api.openai.com/v1/chat/completions', 'OPENAI_API_KEY', 'max_completion_tokens'),
    'openrouter': ('https://openrouter.ai/api/v1/chat/completions', 'OPENROUTER_API_KEY', 'max_tokens'),
}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def make_request(case, prompt, model, settings, provider):
    question = case['question']
    content = {key: question[key] for key in ('text', 'answer_key', 'max_score', 'score_step', 'criteria')}
    content['marking_policy'] = case['policy']
    content['student_answer'] = case['student_text']
    token_parameter = PROVIDERS[provider][2] if provider in PROVIDERS else 'max_completion_tokens'
    request = {
        'model': model,
        'temperature': settings['temperature'],
        token_parameter: settings['max_completion_tokens'],
        'response_format': {'type': 'json_object'},
        'messages': [{'role': 'system', 'content': prompt},
                     {'role': 'user', 'content': json.dumps(content, ensure_ascii=False)}],
    }
    if provider == 'openrouter':
        request['provider'] = {'allow_fallbacks': False, 'require_parameters': True}
    return request


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def live_provider(provider, key):
    endpoint = PROVIDERS[provider][0]
    opener = build_opener(RejectRedirects())

    def complete(body, _case, _run):
        request = Request(endpoint, data=json.dumps(body).encode('utf-8'), method='POST',
                          headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
        try:
            response = opener.open(request, timeout=120)
        except HTTPError as error:
            response = error
        except (URLError, TimeoutError, OSError) as error:
            return None, None, type(error).__name__
        problem = 'http_error' if isinstance(response, HTTPError) else None
        with response:
            try:
                raw = response.read()
            except IncompleteRead as error:
                raw, problem = error.partial, 'incomplete_http_body'
            except (TimeoutError, OSError) as error:
                return response.status, None, type(error).__name__
            return response.status, raw.decode('utf-8', errors='surrogateescape'), problem

    return complete


def fake_provider(request, case, run):
    response = case['fake_responses'][run - 1]
    if response.get('transport_error'):
        return None, None, 'synthetic_transport_error'
    return 200, json.dumps({
        'model': request['model'],
        'choices': [{'finish_reason': 'stop', 'message': {'content': response.get('raw_content', json.dumps(response))}}],
    }), None


def decimal_mark(value):
    if type(value) not in (int, float, Decimal):
        raise ValueError('invalid_mark')
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError('invalid_mark') from error
    if not number.is_finite():
        raise ValueError('invalid_mark')
    return number


def parse_proposal(body, question):
    try:
        response = json.loads(body)
        model = response['model']
        choice, = response['choices']
        if choice['finish_reason'] != 'stop' or not isinstance(model, str) or not model.strip():
            raise ValueError('incomplete_response')
        def unique_fields(items):
            fields = dict(items)
            if len(fields) != len(items):
                raise ValueError('duplicate_json_keys')
            return fields

        proposal = json.loads(choice['message']['content'], parse_float=Decimal, object_pairs_hook=unique_fields)
    except (KeyError, TypeError, IndexError, ValueError) as error:
        raise ValueError('invalid_or_incomplete_response') from error
    if (not isinstance(proposal, dict) or set(proposal) != {'criteria', 'score', 'needs_review'}
            or type(proposal['needs_review']) is not bool or not isinstance(proposal['criteria'], list)):
        raise ValueError('invalid_proposal_shape')
    expected = {row['id']: row for row in question['criteria']}
    marks = {}
    for row in proposal['criteria']:
        if not isinstance(row, dict) or set(row) != {'id', 'points'} or not isinstance(row['id'], str):
            raise ValueError('invalid_criterion_shape')
        identifier = row['id']
        if identifier in marks or identifier not in expected:
            raise ValueError('unknown_or_duplicate_criterion')
        criterion = expected[identifier]
        points, maximum = decimal_mark(row['points']), decimal_mark(criterion['points'])
        if not 0 <= points <= maximum:
            raise ValueError('criterion_out_of_bounds')
        if (criterion['scoring_type'] == 'binary' or criterion.get('partial_credit_allowed') is False) and points not in (0, maximum):
            raise ValueError('binary_criterion_received_partial_credit')
        marks[identifier] = points
    if marks.keys() != expected.keys():
        raise ValueError('missing_criterion')
    score = decimal_mark(proposal['score'])
    if score != sum(marks.values()) or not 0 <= score <= decimal_mark(question['max_score']):
        raise ValueError('invalid_question_total')
    if score % decimal_mark(question['score_step']):
        raise ValueError('question_total_off_grid')
    return score, proposal['needs_review'], model


def append_event(stream, event):
    stream.write(json.dumps(event, ensure_ascii=True, allow_nan=False) + '\n')
    stream.flush()
    os.fsync(stream.fileno())


def run_batch(cases, output, protocol, prompt, provider, model, complete, registration, dry_run):
    settings = protocol['provider_settings']
    attempts = settings['attempts']
    write_json(output / 'manifest.json', {
        'started_utc': timestamp(), 'dry_run': dry_run, 'preregistration_commit': registration,
        'prompt_sha256': sha256(PROMPT), 'protocol_sha256': sha256(PROTOCOL),
        'provider': provider, 'model': model, 'parameters': settings,
        'scheduled_answers': len(cases), 'scheduled_attempts': len(cases) * attempts,
        'frozen_sha256': None if dry_run else protocol['frozen_sha256'],
    })
    counts = {str(run): {'scored': 0, 'failed': 0} for run in range(1, attempts + 1)}
    actual_model = None
    with (output / 'raw.jsonl').open('x', encoding='utf-8') as raw, (output / 'grades.csv').open('x', newline='', encoding='utf-8') as grades:
        writer = csv.DictWriter(grades, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        for run in range(1, attempts + 1):
            for case in cases:
                request = make_request(case, prompt, model, settings, provider)
                attempt = {'answer_id': case['answer_id'], 'run': run, 'provider': provider, 'requested_model': model}
                append_event(raw, {**attempt, 'event': 'request', 'timestamp_utc': timestamp(), 'request': request})
                started = perf_counter()
                http_status, body, problem = complete(request, case, run)
                elapsed = perf_counter() - started
                # The provider's model identifier is also preserved verbatim in this body.
                append_event(raw, {**attempt, 'event': 'response', 'timestamp_utc': timestamp(),
                                   'duration_seconds': elapsed, 'http_status': http_status,
                                   'transport_error': problem, 'raw_body': body})
                score = flag = None
                if not problem:
                    try:
                        value, review, response_model = parse_proposal(body, case['question'])
                        if actual_model is not None and actual_model != response_model:
                            raise ValueError('provider_model_changed')
                        actual_model = response_model
                        score, flag = value, review
                    except ValueError as error:
                        problem = str(error)
                status = 'failed' if problem else 'scored'
                counts[str(run)][status] += 1
                writer.writerow(export_row({**case, 'max_score': case['question']['max_score']}, run=run, score=score,
                                           status=status, flagged=flag, error=problem or ''))
                grades.flush()
    write_json(output / 'completion.json', {'finished_utc': timestamp(), 'actual_model': actual_model, 'runs': counts,
                                           'grades_sha256': sha256(output / 'grades.csv'),
                                           'raw_sha256': sha256(output / 'raw.jsonl')})
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true')
    mode.add_argument('--validate-only', action='store_true')
    mode.add_argument('--live', action='store_true')
    parser.add_argument('--cohort-root', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--confirm-external-transcriptions', action='store_true',
                        help='Use only after explicit approval for this provider and the checked student text.')
    args = parser.parse_args()
    try:
        registration = registered_commit()
        protocol = read_json(PROTOCOL)
        if args.dry_run:
            if args.cohort_root or args.confirm_external_transcriptions:
                raise ValueError('The fake provider uses only the synthetic fixture.')
            cases = read_json(EVAL / 'fixtures' / 'synthetic_cases.json')
            provider, model, complete = 'fake', 'synthetic-fixture', fake_provider
        else:
            if not args.cohort_root:
                raise ValueError('Supply --cohort-root for the checked-text cohort.')
            cases = frozen_cases(args.cohort_root, protocol)
            if args.validate_only:
                if args.output or args.confirm_external_transcriptions:
                    raise ValueError('Validation does not create outputs or send a request.')
                print(json.dumps({'validated_answers': len(cases), 'inference_performed': False,
                                  'preregistration_commit': registration}))
                return
            if not args.confirm_external_transcriptions:
                raise ValueError('Explicit provider and student transcription approval is required for a live run.')
            provider = os.environ.get('MISRA_BASELINE_PROVIDER', '').strip()
            model = os.environ.get('MISRA_BASELINE_MODEL', '').strip()
            if provider not in PROVIDERS or not model:
                raise ValueError('Set MISRA_BASELINE_PROVIDER (openai or openrouter) and MISRA_BASELINE_MODEL.')
            key_variable = PROVIDERS[provider][1]
            key = os.environ.get(key_variable, '').strip()
            if not key:
                raise ValueError(f'Set {key_variable} before running the approved live baseline.')
            if provider == 'openrouter' and model.startswith('openrouter/'):
                raise ValueError('Choose a specific model, not a router alias.')
            complete = live_provider(provider, key)
        if not args.output:
            raise ValueError('Supply --output with a new path beneath private/.')
        output = new_private_output(args.output)
        counts = run_batch(cases, output, protocol, PROMPT.read_text(encoding='utf-8'), provider, model,
                           complete, registration, args.dry_run)
        print(json.dumps({'runs': counts, 'dry_run': args.dry_run, 'inference_performed': not args.dry_run}))
    except (OSError, KeyError, ValueError) as error:
        parser.exit(2, f'Baseline stopped: {error if type(error) is ValueError else type(error).__name__}\n')


if __name__ == '__main__':
    main()
