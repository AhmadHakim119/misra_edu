"""Score a paired marking study from de-identified grading and audit CSVs."""

import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
from pathlib import Path
from statistics import mean, median
import unicodedata

GRADES = ('paper_id', 'question_id', 'criterion_id', 'run', 'points', 'max_points', 'wall_seconds', 'teacher_seconds')
ANSWERS = ('paper_id', 'question_id', 'transcription', 'language', 'handwriting', 'question_type',
           'answer_present', 'transcription_verified')
OBSERVATIONS = ('paper_id', 'question_id', 'mapped_question_id', 'transcription', 'flagged', 'extracted')
OPERATIONS = ('paper_id', 'status', 'cost_usd')


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def numeric(value, label, *, optional=False):
    if optional and not value:
        return None
    try:
        parsed = Decimal(value)
    except (InvalidOperation, TypeError):
        raise ValueError(f'{label} must be numeric.') from None
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f'{label} must be finite and nonnegative.')
    return parsed


def rows(path, fields):
    if path is None:
        return
    with path.open(encoding='utf-8-sig', newline='') as stream:
        records = csv.DictReader(stream)
        headings = records.fieldnames or []
        if not set(fields).issubset(headings) or len(headings) != len(set(headings)):
            raise ValueError(f'{path.name} has missing or repeated columns.')
        for line, row in enumerate(records, 2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f'{path.name} line {line} has the wrong number of columns.')
            yield line, row


def indexed_rows(path, fields, key_fields):
    result = {}
    for line, row in rows(path, fields):
        key = tuple(row[name].strip() for name in key_fields)
        if not all(key) or key in result:
            raise ValueError(f'{path.name} line {line} has blank or repeated identifiers.')
        result[key] = row
    return result


def read_export(path):
    scores, timings, reviewed = defaultdict(dict), {}, {}
    for line, row in rows(path, GRADES):
        key = tuple(row[name].strip() for name in GRADES[:3])
        run = row['run']
        if not all(key) or run not in {'1', '2'} or key in scores[run]:
            raise ValueError(f'{path.name} line {line} has blank or repeated IDs or an invalid run.')
        maximum = numeric(row['max_points'], 'max_points')
        points = numeric(row['points'], 'points', optional=True)
        final = numeric(row.get('final_points'), 'final_points', optional=True)
        if (not maximum or points is not None and points > maximum or final is not None and final > maximum):
            raise ValueError(f'{path.name} line {line} has an invalid mark.')
        scores[run][key] = points, maximum
        if run == '1' and final is not None:
            reviewed[key] = final
        timestamp = tuple(numeric(row[name], name, optional=True) for name in GRADES[-2:])
        if timings.setdefault((run, key[0]), timestamp) != timestamp:
            raise ValueError(f'{path.name} has inconsistent timing for a paper run.')
    return scores, timings, reviewed


def matched_rows(reference, predictions):
    if predictions.keys() - reference.keys():
        raise ValueError('An export includes criteria outside the reference roster.')
    matched = {}
    for key, (expected, maximum) in reference.items():
        points, reported_max = predictions.get(key, (None, maximum))
        if reported_max != maximum:
            raise ValueError('A criterion maximum differs across exports.')
        matched[key] = expected, points, maximum
    return matched


def totals_by(matched, fields):
    groups = defaultdict(list)
    for key, row in matched.items():
        groups[key[:fields]].append(row)
    return {
        key: (sum(a for a, _, _ in values),
              sum(b for _, b, _ in values) if all(b is not None for _, b, _ in values) else None,
              sum(m for _, _, m in values))
        for key, values in groups.items()
    }


def quadratic_weighted_kappa(complete):
    def band(points, maximum):
        return int((100 * points / maximum).to_integral_value(rounding=ROUND_HALF_UP))

    scaled = [(band(expected, maximum), band(actual, maximum)) for expected, actual, maximum in complete]
    if not scaled:
        return None
    teacher, candidate = (Counter(pair[i] for pair in scaled) for i in (0, 1))
    expected = sum(n_a * n_b * (a - b) ** 2 for a, n_a in teacher.items()
                   for b, n_b in candidate.items()) / len(scaled)
    observed = sum((a - b) ** 2 for a, b in scaled)
    return 1 - observed / expected if expected else None


def mark_metrics(matched):
    expected_count = len(matched)
    scored = [(a, b, maximum) for a, b, maximum in matched.values() if b is not None]
    exact = sum(a == b for a, b, _ in scored)
    return {'expected_criteria': expected_count, 'scored_criteria': len(scored),
            'exact_agreement_all_expected': ratio(exact, expected_count),
            'exact_agreement_scored_only': ratio(exact, len(scored))}


def total_metrics(totals):
    complete = [(a, b, maximum) for a, b, maximum in totals.values() if b is not None]
    errors = [b - a for a, b, _ in complete]
    normalized = [(b - a) / m for a, b, m in complete]
    return {
        'expected_totals': len(totals),
        'scored_totals': len(complete),
        'mae_marks': float(mean(map(abs, errors))) if errors else None,
        'mae_percent_of_maximum': 100 * float(mean(map(abs, normalized))) if normalized else None,
        'bias_marks_candidate_minus_reference': float(mean(errors)) if errors else None,
        'bias_percent_of_maximum': 100 * float(mean(normalized)) if normalized else None,
        'within_half_mark_all_expected': ratio(sum(abs(e) <= Decimal('.5') for e in errors), len(totals)),
        'within_ten_percent_all_expected': ratio(sum(abs(e) <= Decimal('.1') for e in normalized), len(totals)),
        'quadratic_weighted_kappa_0_to_100': quadratic_weighted_kappa(complete),
    }


def time_metrics(timings):
    result = {}
    for index, name in enumerate(GRADES[-2:]):
        values = [float(times[index]) for (run, _), times in timings.items() if run == '1' and times[index] is not None]
        result[name] = {'papers_measured': len(values), 'median': median(values) if values else None}
    return result


def paired_time_savings(teacher, candidate, papers, completed):
    deltas = []
    for paper in papers & completed:
        baseline = teacher.get(('1', paper), (None, None))[1]
        review = candidate.get(('1', paper), (None, None))[1]
        if baseline is not None and review is not None:
            deltas.append(baseline - review)
    return {'papers_measured': len(deltas), 'median_active_seconds_saved': float(median(deltas)) if deltas else None}


def edit_distance(expected, observed):
    previous = list(range(len(observed) + 1))
    for i, a in enumerate(expected, 1):
        current = [i]
        for j, b in enumerate(observed, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def normalized(text):
    return ' '.join(unicodedata.normalize('NFKC', text).split())


def boolean(value, label):
    cleaned = value.strip().lower()
    if cleaned not in {'true', 'false'}:
        raise ValueError(f'{label} must be true or false.')
    return cleaned == 'true'


def reading_metrics(answers, observations):
    present = {key for key, row in answers.items() if boolean(row['answer_present'], 'answer_present')}
    extracted = {key for key, row in observations.items() if boolean(row['extracted'], 'extracted')}
    if any(key not in extracted and (row['mapped_question_id'].strip() or row['transcription'].strip())
           for key, row in observations.items()):
        raise ValueError('An unextracted answer cannot have a mapped question or transcription.')
    found = len(present & extracted)
    correct = sum(observations[key]['mapped_question_id'].strip() == key[1] for key in present & extracted)
    refs = [(normalized(row['transcription']), normalized(observations.get(key, {}).get('transcription', '')))
            for key, row in answers.items() if boolean(row['transcription_verified'], 'transcription_verified')]
    return {
        'expected_answers': len(present), 'extracted_answers': found, 'correctly_mapped': correct,
        'mapping_accuracy_all_expected': ratio(correct, len(present)),
        'mapping_accuracy_among_extracted': ratio(correct, found),
        'missed_answers': len(present) - found,
        'false_extractions_on_blank_answers': len((answers.keys() - present) & extracted),
        'ocr_reference_answers': len(refs),
        'character_error_rate': ratio(sum(edit_distance(a, b) for a, b in refs), sum(len(a) for a, _ in refs)),
        'word_error_rate': ratio(sum(edit_distance(a.split(), b.split()) for a, b in refs),
                               sum(len(a.split()) for a, _ in refs)),
    }


def review_metrics(matched, observations):
    wrong = {key[:2] for key, (a, b, _) in matched.items() if b is not None and a != b}
    missing = {key[:2] for key, (_, b, _) in matched.items() if b is None}
    needs_correction = wrong | missing
    expected = {key[:2] for key in matched}
    flags = {key: row['flagged'].strip().lower() for key, row in observations.items()}
    if any(value not in {'', 'true', 'false'} for value in flags.values()):
        raise ValueError('Flagged must be true, false or blank.')
    known = {key for key in expected if flags.get(key) in {'true', 'false'}}
    flagged = {key for key in known if flags[key] == 'true'}
    hits = len(flagged & needs_correction)
    return {
        'answers_with_known_flag_state': len(known), 'answers_expected': len(expected),
        'wrong_scored_answers': len(wrong), 'wrong_or_missing_answers': len(needs_correction),
        'flagged_answers': len(flagged),
        'known_unflagged_wrong_answers': len((wrong & known) - flagged),
        'wrong_answers_without_flag_data': len(wrong - known),
        'flag_recall': ratio(len(flagged & wrong), len(wrong)) if wrong <= known else None,
        'flag_recall_including_missing': ratio(hits, len(needs_correction)) if needs_correction <= known else None,
        'flag_precision': ratio(hits, len(flagged)) if expected <= known else None,
        'review_load': ratio(len(flagged), len(expected)) if expected <= known else None,
    }


def operation_metrics(operations, papers):
    if set(operations) - {(paper,) for paper in papers}:
        raise ValueError('Operations include papers outside the study roster.')
    statuses = Counter(row['status'].strip() for row in operations.values())
    if statuses.keys() - {'completed', 'failed', 'stuck'}:
        raise ValueError('Operations status must be completed, failed or stuck.')
    costs = [numeric(row['cost_usd'], 'cost_usd', optional=True) for row in operations.values()]
    costs = [cost for cost in costs if cost is not None]
    return {
        'papers_with_status': len(operations), 'papers_expected': len(papers), 'statuses': dict(statuses),
        'failed_or_stuck_share': ratio(statuses['failed'] + statuses['stuck'], len(operations)),
        'papers_with_recorded_cost': len(costs), 'mean_recorded_cost_usd': float(mean(costs)) if costs else None,
    }


def workflow_metrics(reference, exported, teacher_times, answers, observations, operations):
    scores, timings, reviewed = exported
    first = matched_rows(reference, scores.get('1', {}))
    second = matched_rows(reference, scores.get('2', {}))
    questions = {key[:2] for key in first}
    if observations is not None and observations.keys() - questions:
        raise ValueError('Observed answers include IDs outside the study roster.')
    papers = {key[0] for key in first}
    corrections = {key[0] for key, (expected, actual, _) in first.items() if expected != actual}
    incomplete = {key[0] for key, (_, actual, _) in first.items() if actual is None and key not in reviewed}
    repeat = {key: (first[key][1], second[key][1]) for key in first
              if first[key][1] is not None and second[key][1] is not None}
    strata = {}
    for field in ('language', 'handwriting', 'question_type'):
        buckets = defaultdict(dict)
        for key, record in first.items():
            label = answers.get(key[:2], {}).get(field, '').strip() or 'unrecorded'
            buckets[label][key] = record
        strata[field] = {label: mark_metrics(group) for label, group in sorted(buckets.items())}
    reviewed_proposals = {key: final for key, final in reviewed.items() if first[key][1] is not None}
    return {
        'criterion_grades': mark_metrics(first), 'question_totals': total_metrics(totals_by(first, 2)),
        'paper_totals': total_metrics(totals_by(first, 1)),
        'papers': len(papers), 'papers_needing_correction': len(corrections),
        'repeat_pairs': len(repeat), 'repeat_expected_pairs': len(first),
        'repeat_exact_agreement': ratio(sum(a == b for a, b in repeat.values()), len(repeat)),
        'strata': strata,
        'time_per_paper': time_metrics(timings),
        'paired_time_savings': paired_time_savings(teacher_times, timings, papers, papers - incomplete),
        'criteria_reviewed': len(reviewed),
        'reviewed_criteria_with_proposals': len(reviewed_proposals),
        'missing_proposals_filled_by_instructor': len(reviewed) - len(reviewed_proposals),
        'override_rate': ratio(sum(first[key][1] != final for key, final in reviewed_proposals.items()), len(reviewed_proposals)),
        'reading': reading_metrics(answers, observations) if observations is not None and answers else None,
        'review': review_metrics(first, observations) if observations is not None else None,
        'operations': operation_metrics(operations, papers) if operations else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('teacher-a', 'teacher-b', 'reference', 'chatbot', 'misra'):
        parser.add_argument(f'--{name}', type=Path, required=True)
    parser.add_argument('--answers', type=Path, help='Independent answer/mapping and handwriting reference.')
    for arm in ('chatbot', 'misra'):
        parser.add_argument(f'--{arm}-observations', type=Path)
        parser.add_argument(f'--{arm}-operations', type=Path)
    args = parser.parse_args()
    try:
        teacher_a, teacher_times, _ = read_export(args.teacher_a)
        teacher_b, _, _ = read_export(args.teacher_b)
        reference, _, _ = read_export(args.reference)
        gold = reference.get('1', {})
        if not gold or any(points is None for points, _ in gold.values()):
            raise ValueError('The adjudicated reference needs a mark for every criterion.')
        for teacher in (teacher_a, teacher_b):
            if any(b is None for _, b, _ in matched_rows(gold, teacher.get('1', {})).values()):
                raise ValueError('Both independent teachers must score the entire reference cohort.')
        human = matched_rows(teacher_a['1'], teacher_b['1'])
        results = {'teacher_vs_teacher': {'criteria': mark_metrics(human), 'question_totals': total_metrics(totals_by(human, 2)),
                                          'paper_totals': total_metrics(totals_by(human, 1))},
                   'teacher_alone_time': time_metrics(teacher_times)}
        answers = indexed_rows(args.answers, ANSWERS, ANSWERS[:2])
        if answers.keys() - {key[:2] for key in gold}:
            raise ValueError('The independent answer audit includes IDs outside the study roster.')
        for arm in ('chatbot', 'misra'):
            observation_file = getattr(args, f'{arm}_observations')
            observed = indexed_rows(observation_file, OBSERVATIONS, OBSERVATIONS[:2]) if observation_file else None
            operations = indexed_rows(getattr(args, f'{arm}_operations'), OPERATIONS, OPERATIONS[:1])
            exported = read_export(getattr(args, arm))
            metrics = workflow_metrics(gold, exported, teacher_times, answers, observed, operations)
            metrics['agreement_with_each_teacher'] = {
                name: mark_metrics(matched_rows(teacher['1'], exported[0].get('1', {})))
                for name, teacher in (('teacher_a', teacher_a), ('teacher_b', teacher_b))
            }
            results[arm] = metrics
        results['pitch'] = {
            'teacher_a_vs_teacher_b_criterion_agreement': results['teacher_vs_teacher']['criteria']['exact_agreement_all_expected'],
            **{arm: {
                'criterion_agreement_with_teacher_a': results[arm]['agreement_with_each_teacher']['teacher_a']['exact_agreement_all_expected'],
                'mapping_accuracy': (results[arm]['reading'] or {}).get('mapping_accuracy_all_expected'),
                'flag_recall': (results[arm]['review'] or {}).get('flag_recall'),
                'median_active_seconds_saved': results[arm]['paired_time_savings']['median_active_seconds_saved'],
            } for arm in ('chatbot', 'misra')},
        }
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(results, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
