"""File contracts for the isolated checked-text comparison."""

import csv
import hashlib
import json
from pathlib import Path
import subprocess


EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parent
PROMPT = EVAL / 'baseline_prompt.md'
PROTOCOL = EVAL / 'protocol.json'
REGISTERED_FILES = (PROMPT, PROTOCOL, EVAL / 'PREREGISTRATION.md')
GRADE_FIELDS = ('paper_id', 'question_id', 'criterion_id', 'run', 'points', 'max_points',
                'wall_seconds', 'teacher_seconds', 'final_points')
EXPORT_FIELDS = GRADE_FIELDS + ('exam_version', 'group_id', 'status', 'flagged', 'hard_flagged', 'error')
QUESTION_TOTAL = 'question_total'
CASE_FIELDS = {'answer_id', 'paper_id', 'group_id', 'exam_version', 'question_id', 'split', 'student_text',
               'transcription_checked', 'student_work_preserved', 'teacher_marks_absent', 'group_checked', 'review_provenance'}


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def write_json(path, value):
    with Path(path).open('x', encoding='utf-8') as target:
        json.dump(value, target, indent=2, ensure_ascii=False, allow_nan=False)
        target.write('\n')


def new_private_output(path):
    path = Path(path).resolve()
    private = (ROOT / 'private').resolve()
    if path == private or not path.is_relative_to(private):
        raise ValueError('Use a new output directory beneath the repository private/ directory.')
    path.mkdir(parents=True, exist_ok=False)
    return path


def registered_commit():
    """Require the exact committed prompt and protocol before work can be sent."""
    try:
        paths = [p.relative_to(ROOT).as_posix() for p in REGISTERED_FILES]
        commit = subprocess.check_output(['git', 'log', '-1', '--format=%H', '--', *paths], cwd=ROOT).decode().strip()
        if not commit:
            raise ValueError('Commit the preregistration before running the baseline.')
        for path, relative in zip(REGISTERED_FILES, paths):
            saved = subprocess.check_output(['git', 'show', f'{commit}:{relative}'], cwd=ROOT)
            if saved != path.read_bytes().replace(b'\r\n', b'\n'):
                raise ValueError(f'The working {path.name} differs from the committed preregistration.')
        return commit
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError('The committed preregistration could not be verified.') from error


def validate_frozen_files(root, protocol):
    for relative, expected in protocol['frozen_sha256'].items():
        if sha256(root / relative) != expected:
            raise ValueError(f'Frozen input hash mismatch: {relative}')


def frozen_cases(root, protocol):
    root = Path(root)
    validate_frozen_files(root, protocol)
    guide = read_json(root / 'marking-guide-DRAFT.json')
    approval = read_json(root / 'approval-record.json')['guide']
    if approval['approved'] is not True or approval['sha256'] != sha256(root / 'marking-guide-DRAFT.json'):
        raise ValueError('Approval does not cover the exact guide.')
    questions = {row['id']: row for row in guide['questions']}
    cases = []
    seen = set()
    for exam, counts in protocol['cohorts'].items():
        cohort = read_json(root / 'frozen-cohorts-v1' / f'{exam}-cases.json')
        if len(cohort) != counts['answers'] or len({row['paper_id'] for row in cohort}) != counts['papers']:
            raise ValueError(f'{exam} roster counts differ from the preregistered counts.')
        for row in cohort:
            if (set(row) != CASE_FIELDS or row['exam_version'] != exam or row['answer_id'] in seen
                    or not isinstance(row['student_text'], str)
                    or not all(row[key] is True for key in ('group_checked', 'transcription_checked',
                                                             'student_work_preserved', 'teacher_marks_absent'))):
                raise ValueError(f'{exam} has an invalid or unchecked case.')
            question = questions.get(row['question_id'])
            if not question or question['exam_version'] != exam:
                raise ValueError(f'{exam} case and approved guide do not match.')
            cases.append({**row, 'question': question, 'policy': guide['policy']})
            seen.add(row['answer_id'])
    return cases


def export_row(case, *, run=1, score=None, status='', flagged=None, hard_flagged=None, error=''):
    return {
        'paper_id': case['paper_id'], 'question_id': case['question_id'], 'criterion_id': QUESTION_TOTAL,
        'run': run, 'points': score, 'max_points': case['max_score'], 'wall_seconds': None,
        'teacher_seconds': None, 'final_points': None, 'exam_version': case['exam_version'],
        'group_id': case['group_id'], 'status': status, 'flagged': flagged, 'hard_flagged': hard_flagged, 'error': error,
    }


def write_csv(path, rows):
    with path.open('x', newline='', encoding='utf-8') as target:
        writer = csv.DictWriter(target, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def historical_exports(root, protocol, output):
    root = Path(root)
    cases = {row['answer_id']: row for row in frozen_cases(root, protocol)}
    references, marks = {}, {'misra_no_rag': [], 'misra_bm25': []}
    for year, partition in (('F24', 'calibration'), ('F25', 'test')):
        labels = read_json(root / 'frozen-cohorts-v1' / f'{year}-references.json')
        expected = {row['answer_id'] for row in cases.values() if row['exam_version'] == year}
        if len(labels) != len(expected) or {label['answer_id'] for label in labels} != expected:
            raise ValueError(f'{year} reference labels do not match the scheduled cohort.')
        for label in labels:
            case = cases[label['answer_id']]
            identity = ('paper_id', 'question_id', 'group_id', 'exam_version')
            if (not all(case[key] == label[key] for key in identity) or label['unit_level'] != 'individual_question'
                    or label['max_score'] != case['question']['max_score']
                    or not (label['label_checked'] and label['independent_reference'])):
                raise ValueError(f'{year} historical reference does not match the approved question.')
            references[label['answer_id']] = label
        predictions = read_json(root / 'deepseek-v4.1-pilot-v1' / partition / 'predictions.json')
        for condition in ('no_rag', 'bm25'):
            arm = f'misra_{condition}'
            selected = [value for value in predictions if value['condition'] == condition]
            if len(selected) != len(expected) or {value['answer_id'] for value in selected} != expected:
                raise ValueError(f'{year} {condition} archive does not match the scheduled cohort.')
            threshold = protocol['historical_routing_thresholds'][arm]
            for value in selected:
                label = references[value['answer_id']]
                if label['fixed_inputs_sha256'] != value['fixed_inputs_sha256']:
                    raise ValueError('Historical prediction and reference input hashes disagree.')
                scored = value['status'] == 'scored'
                if scored != (value['score'] is not None) or type(value['hard_review_required']) is not bool:
                    raise ValueError('Historical score and status disagree.')
                confidence = value['confidence']
                hard = value['hard_review_required']
                marks[arm].append(export_row(label, score=value['score'], status=value['status'],
                                             flagged=(hard or confidence is None or confidence < threshold) if scored else None,
                                             hard_flagged=hard))
    write_csv(output / 'reference.csv', (export_row(row, score=row['reference_score'], status='scored')
                                         for row in references.values()))
    for arm, values in marks.items():
        write_csv(output / f'{arm}.csv', values)
