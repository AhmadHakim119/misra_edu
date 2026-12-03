"""Compare the three checked-text grading arms against one instructor."""

import argparse
import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from agreement_metrics import paper_blocks, summarize
from study_io import (EVAL, GRADE_FIELDS, PROMPT, PROTOCOL, QUESTION_TOTAL, export_row, historical_exports,
                      new_private_output, read_json, registered_commit, sha256, write_csv, write_json)


ARMS = ('misra_no_rag', 'misra_bm25', 'gpt')
NAMES = {'misra_no_rag': 'MISRA without retrieval', 'misra_bm25': 'MISRA with BM25', 'gpt': 'GPT baseline',
         'teacher_a_vs_teacher_b': 'Optional second instructor'}


@dataclass(frozen=True)
class Grade:
    points: Decimal | None
    maximum: Decimal
    exam_version: str
    group_id: str
    flagged: bool | None = None
    hard_flagged: bool | None = None
    final: Decimal | None = None


def mark(value):
    if value is None or not value.strip():
        return None
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise ValueError('A mark must be a number or blank.') from error
    if not result.is_finite() or result < 0:
        raise ValueError('A mark must be finite and nonnegative.')
    return result


def flag(value):
    normalized = (value or '').strip().lower()
    if normalized in ('true', 'false', ''):
        return {'true': True, 'false': False, '': None}[normalized]
    raise ValueError('Review flags must be true, false, or blank.')


def read_grades(path):
    runs = {1: {}, 2: {}}
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if not set(GRADE_FIELDS[:6]).issubset(columns) or len(columns) != len(set(columns)):
            raise ValueError(f'{path.name} has missing or duplicate grade columns.')
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f'{path.name} contains a malformed CSV row.')
            key = tuple(row[name].strip() for name in GRADE_FIELDS[:3])
            if row['run'] not in ('1', '2') or not all(key):
                raise ValueError(f'{path.name} has an invalid run or missing identifier.')
            run = int(row['run'])
            points, maximum, final = (mark(row.get(name)) for name in ('points', 'max_points', 'final_points'))
            if (key in runs[run] or not maximum or (points is not None and points > maximum)
                    or (final is not None and (run != 1 or final > maximum))):
                raise ValueError(f'{path.name} has duplicate rows or marks outside allowed bounds.')
            status = row.get('status', '').strip()
            if status and (status not in ('scored', 'failed', 'abstained', 'missing', 'unavailable')
                           or (status == 'scored') != (points is not None)):
                raise ValueError(f'{path.name} has an invalid status or treats a failure as a mark.')
            runs[run][key] = Grade(points, maximum, row.get('exam_version', '').strip(), row.get('group_id', '').strip(),
                                   flag(row.get('flagged')), flag(row.get('hard_flagged')), final)
    return runs


def validate_roster(runs, reference):
    for grades in runs.values():
        if grades.keys() - reference.keys():
            raise ValueError('An arm includes rows outside the instructor roster.')
        for key, grade in grades.items():
            label = reference[key]
            if (grade.maximum != label.maximum or (grade.exam_version and grade.exam_version != label.exam_version)
                    or (grade.group_id and grade.group_id != label.group_id)):
                raise ValueError('An arm differs from the instructor roster in maximum marks or paper assignment.')


def validate_reference(runs):
    reference = runs[1]
    if runs[2] or not reference or any(row.points is None for row in reference.values()):
        raise ValueError('The instructor file must contain one complete run 1 reference roster.')
    unit = {key[2] == QUESTION_TOTAL for key in reference}
    if len(unit) != 1:
        raise ValueError('Question totals and criterion marks cannot be mixed in one reference roster.')
    groups, papers = {}, {}
    for key, grade in reference.items():
        paper = key[0]
        group = grade.group_id or paper
        assignment = (grade.exam_version, group)
        if papers.setdefault(paper, assignment) != assignment or groups.setdefault(group, paper) != paper:
            raise ValueError('A resampling group must identify exactly one paper in one cohort.')
    return reference, 'question' if True in unit else 'criterion'


def targets(f25, goals):
    exact = f25['question_totals']['exact_all_expected']['value']
    recall = f25['review']['recall']['value']
    return {name: {'target': minimum, 'value': value,
                   'status': 'unavailable' if value is None else 'met' if value >= minimum else 'missed'}
            for name, value, minimum in (('exact_agreement', exact, goals['exact_all_expected_min']),
                                         ('flag_recall', recall, goals['flag_recall_min']))}


def compare(protocol, reference_runs, arms, *, synthetic, teacher_b=None):
    reference, unit = validate_reference(reference_runs)
    if set(arms) != set(ARMS):
        raise ValueError('Supply exactly the three registered grading arms.')
    scopes = {'pooled': reference}
    for year in ('F24', 'F25'):
        selected = {key: grade for key, grade in reference.items() if grade.exam_version == year}
        if selected:
            scopes[year] = selected
    report = {'synthetic': synthetic, 'comparison': 'agreement with one instructor', 'unit': unit,
              'bootstrap': protocol['bootstrap'], 'arms': {}}
    all_arms = dict(arms)
    if teacher_b is not None:
        if teacher_b[2] or set(teacher_b[1]) != set(reference) or any(row.points is None for row in teacher_b[1].values()):
            raise ValueError('The optional second instructor must score the complete run 1 roster.')
        all_arms['teacher_a_vs_teacher_b'] = teacher_b
    for arm, runs in all_arms.items():
        validate_roster(runs, reference)
        result = report['arms'].setdefault(arm, {})
        for scope, selected in scopes.items():
            blocks = paper_blocks(selected, runs[1], runs[2])
            result[scope] = summarize(blocks, protocol, any(key in selected for key in runs[2]))
        if 'F25' in result and arm in ARMS:
            result['f25_targets'] = targets(result['F25'], protocol['f25_targets'])
        if result['pooled']['repeat']['exact']['value'] is None:
            result['repeat_note'] = 'No scored pair from runs 1 and 2 was available.'
        if result['pooled']['after_review']['exact']['value'] is None:
            result['review_note'] = 'No explicit, linked instructor decisions were supplied in final_points.'
    return report


def synthetic_exports(output):
    cases = read_json(EVAL / 'fixtures' / 'synthetic_cases.json')
    values = read_json(EVAL / 'fixtures' / 'synthetic_marks.json')
    for arm, marks in values.items():
        if len(marks) != len(cases):
            raise ValueError('The synthetic comparison inputs have different rosters.')
        rows = []
        for case, value in zip(cases, marks):
            value = {'score': value} if arm == 'reference' else dict(value)
            final = value.pop('final_points', None)
            row = export_row({**case, 'max_score': case['question']['max_score']},
                             status='scored' if value['score'] is not None else 'failed', **value)
            rows.append({**row, 'final_points': final})
        write_csv(output / f'{arm}.csv', rows)


def verify_baseline_export(path, synthetic, registration):
    manifest = read_json(path.parent / 'manifest.json')
    completion = read_json(path.parent / 'completion.json')
    if (manifest['dry_run'] is not synthetic or manifest['preregistration_commit'] != registration
            or manifest['protocol_sha256'] != sha256(PROTOCOL) or manifest['prompt_sha256'] != sha256(PROMPT)
            or (not synthetic and manifest['frozen_sha256'] != read_json(PROTOCOL)['frozen_sha256'])
            or path.name != 'grades.csv' or sha256(path) != completion['grades_sha256']
            or sha256(path.parent / 'raw.jsonl') != completion['raw_sha256']):
        raise ValueError('The baseline export does not match the registered, completed run.')


def display(name, value):
    if value['value'] is None:
        return 'null'
    as_percent = name not in ('mae_marks', 'mae_percent', 'bias_marks', 'bias_percent', 'qwk',
                              'linear_weighted_kappa', 'unflagged_disagreements', 'failures_filled')
    scale = 100 if as_percent else 1
    unit = '%' if as_percent or name in ('mae_percent', 'bias_percent') else ''
    if name in ('unflagged_disagreements', 'failures_filled'):
        reading = str(value['value'])
    else:
        reading = f"{value['value'] * scale:.2f}{unit}"
    if value['numerator'] is not None:
        reading += f" ({value['numerator']}/{value['denominator']})"
    elif value['denominator'] is not None:
        reading += f" (n={value['denominator']})"
    interval = value['interval_95']
    if interval:
        reading += f' [{interval[0] * scale:.2f}, {interval[1] * scale:.2f}]{unit}'
    return reading


def markdown(report):
    lines = ['# Checked-text grading comparison', '']
    if report['synthetic']:
        lines += ['**SYNTHETIC FIXTURES ONLY. These are NOT real evaluation results.**', '']
    else:
        lines += ['F25 is a small historical cohort. Totals are over the checked roster.', '']
    lines += ['Agreement with one instructor.',
              f"{report['bootstrap']['samples']} paired paper bootstrap draws, fixed seed {report['bootstrap']['seed']}. "
              'Brackets show percentile 95% intervals. Failed proposals are unavailable scores.', '']
    lines += ['## Pooled summary', '',
              '| Arm | Papers | Exact / expected | Exact / scored | Failure rate | Review recall | Known unflagged disagreements |',
              '| --- | ---: | ---: | ---: | ---: | ---: | ---: |']
    for arm, data in report['arms'].items():
        pooled = data['pooled']
        marks, review = pooled['mark_units'], pooled['review']
        cells = [NAMES[arm], str(pooled['papers']), display('exact_all_expected', marks['exact_all_expected']),
                 display('exact_scored_only', marks['exact_scored_only']), display('failure_rate', marks['failure_rate']),
                 display('recall', review['recall']), display('unflagged_disagreements', review['unflagged_disagreements'])]
        lines.append('| ' + ' | '.join(cells) + ' |')
    lines.append('')
    for arm, data in report['arms'].items():
        lines += [f'## {NAMES[arm]}', '']
        for scope in ('pooled', 'F24', 'F25'):
            if scope not in data:
                continue
            sample = data[scope]
            lines += [f"### {scope} ({sample['papers']} papers, {sample['questions']} questions, {sample['mark_units_count']} mark units)",
                      '', '| Unit or operation | Metric | Value |', '| --- | --- | --- |']
            for group in ('mark_units', 'question_totals', 'paper_subtotals', 'review', 'hard_flags', 'repeat', 'after_review'):
                for name, value in sample[group].items():
                    lines.append(f"| {group.replace('_', ' ')} | {name.replace('_', ' ')} | {display(name, value)} |")
            lines.append('')
        for name, goal in data.get('f25_targets', {}).items():
            lines.append(f"- F25 {name.replace('_', ' ')} target ≥ {goal['target']:.0%} — **{goal['status']}**.")
        for name in ('repeat_note', 'review_note'):
            if name in data:
                lines.append('- ' + data[name])
        lines.append('')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--synthetic', action='store_true')
    mode.add_argument('--frozen-cohort', type=Path)
    mode.add_argument('--reference', type=Path)
    parser.add_argument('--misra-no-rag', type=Path)
    parser.add_argument('--misra-bm25', type=Path)
    parser.add_argument('--gpt', required=True, type=Path)
    parser.add_argument('--teacher-b', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        protocol = read_json(PROTOCOL)
        registration = registered_commit()
        verify_baseline_export(args.gpt, args.synthetic, registration)
        if args.reference:
            if not args.misra_no_rag or not args.misra_bm25:
                raise ValueError('Supply both MISRA CSV arms with a custom reference.')
            reference_path, no_rag, bm25 = args.reference, args.misra_no_rag, args.misra_bm25
            output = new_private_output(args.output)
        else:
            if args.misra_no_rag or args.misra_bm25:
                raise ValueError('The selected mode builds MISRA inputs from its original files.')
            output = new_private_output(args.output)
            if args.synthetic:
                synthetic_exports(output)
            else:
                historical_exports(args.frozen_cohort, protocol, output)
            reference_path, no_rag, bm25 = (output / f'{arm}.csv' for arm in ('reference', *ARMS[:2]))
        arms = {arm: read_grades(path) for arm, path in zip(ARMS, (no_rag, bm25, args.gpt))}
        report = compare(protocol, read_grades(reference_path), arms, synthetic=args.synthetic,
                         teacher_b=read_grades(args.teacher_b) if args.teacher_b else None)
        report['preregistration_commit'] = registration
        report['input_sha256'] = {name: sha256(path) for name, path in zip(('reference', *ARMS),
                                                                          (reference_path, no_rag, bm25, args.gpt))}
        if args.teacher_b:
            report['input_sha256']['teacher_b'] = sha256(args.teacher_b)
        write_json(output / 'results.json', report)
        with (output / 'results.md').open('x', encoding='utf-8') as file:
            file.write(markdown(report))
        print(json.dumps({'results_written': True, 'synthetic': args.synthetic, 'arms': list(report['arms'])}))
    except (OSError, KeyError, ValueError) as error:
        parser.exit(2, f'Comparison stopped: {error if type(error) is ValueError else type(error).__name__}\n')


if __name__ == '__main__':
    main()
