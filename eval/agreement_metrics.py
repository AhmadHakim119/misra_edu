"""Agreement with one instructor, with uncertainty clustered by student paper."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import ceil
import random


@dataclass(frozen=True)
class Mark:
    expected: Decimal
    maximum: Decimal
    proposal: Decimal | None
    repeat: Decimal | None = None
    flagged: bool | None = None
    hard_flagged: bool | None = None
    final: Decimal | None = None


@dataclass(frozen=True)
class Paper:
    exam_version: str
    marks: tuple[Mark, ...]
    questions: tuple[Mark, ...]
    total: Mark


@dataclass(frozen=True)
class Measure:
    value: float | int | None
    numerator: int | None = None
    denominator: int | None = None


def fraction(numerator, denominator):
    return Measure(numerator / denominator if denominator else None, numerator, denominator)


def average(values):
    return Measure(float(sum(values) / len(values)) if values else None, denominator=len(values))


def combine_marks(marks):
    def flag(field):
        values = [getattr(mark, field) for mark in marks]
        return True if True in values else None if None in values else False

    return Mark(sum(mark.expected for mark in marks), sum(mark.maximum for mark in marks),
                sum(mark.proposal for mark in marks) if all(mark.proposal is not None for mark in marks) else None,
                flagged=flag('flagged'), hard_flagged=flag('hard_flagged'))


def paper_blocks(reference, first, second):
    papers = defaultdict(list)
    for key, label in sorted(reference.items()):
        proposal = first.get(key)
        repeat = second.get(key)
        mark = Mark(label.points, label.maximum, proposal.points if proposal else None,
                    repeat.points if repeat else None, proposal.flagged if proposal else None,
                    proposal.hard_flagged if proposal else None, proposal.final if proposal else None)
        papers[(label.exam_version, key[0])].append((key[1], mark))
    blocks = []
    for (year, _), entries in sorted(papers.items()):
        grouped = defaultdict(list)
        for question, mark in entries:
            grouped[question].append(mark)
        marks = tuple(mark for _, mark in entries)
        blocks.append(Paper(year, marks, tuple(combine_marks(values) for values in grouped.values()), combine_marks(marks)))
    return blocks


def weighted_kappa(scored, quadratic):
    def band(value, maximum):
        return int((100 * value / maximum).to_integral_value(rounding=ROUND_HALF_UP))

    pairs = [(band(mark.expected, mark.maximum), band(mark.proposal, mark.maximum)) for mark in scored]
    if not pairs:
        return Measure(None, denominator=0)
    left, right = (Counter(pair[index] for pair in pairs) for index in (0, 1))
    if quadratic:
        observed = sum((a - b) ** 2 for a, b in pairs)
        expected = (len(pairs) * (sum(a * a for a, _ in pairs) + sum(b * b for _, b in pairs))
                    - 2 * sum(a for a, _ in pairs) * sum(b for _, b in pairs))
    else:
        observed = sum(abs(a - b) for a, b in pairs)
        expected = sum(na * nb * abs(a - b) for a, na in left.items() for b, nb in right.items())
    return Measure(1 - observed * len(pairs) / expected if expected else None, denominator=len(pairs))


def mark_summary(marks, tolerance, *, kappa):
    scored = [mark for mark in marks if mark.proposal is not None]
    differences = [mark.proposal - mark.expected for mark in scored]
    normalized = [100 * diff / mark.maximum for mark, diff in zip(scored, differences)]
    exact = sum(diff == 0 for diff in differences)
    mark_tolerance, percent_tolerance = tolerance
    return {
        'exact_all_expected': fraction(exact, len(marks)),
        'exact_scored_only': fraction(exact, len(scored)),
        'mae_marks': average([abs(diff) for diff in differences]),
        'mae_percent': average([abs(diff) for diff in normalized]),
        'bias_marks': average(differences),
        'bias_percent': average(normalized),
        'within_mark_tolerance': fraction(sum(abs(diff) <= mark_tolerance for diff in differences), len(marks)),
        'within_percent_tolerance': fraction(sum(abs(diff) <= percent_tolerance for diff in normalized), len(marks)),
        kappa: weighted_kappa(scored, quadratic=kappa == 'qwk'),
        'failure_rate': fraction(len(marks) - len(scored), len(marks)),
    }


def review_summary(questions, attribute):
    scored = [mark for mark in questions if mark.proposal is not None]
    known = [mark for mark in scored if getattr(mark, attribute) is not None]
    disagreements = [mark for mark in scored if mark.proposal != mark.expected]
    flagged = [mark for mark in known if getattr(mark, attribute)]
    caught = sum(mark.proposal != mark.expected for mark in flagged)
    missed = sum(mark.proposal != mark.expected and not getattr(mark, attribute) for mark in known)
    all_flags_known = len(known) == len(scored)
    errors_known = all(getattr(mark, attribute) is not None for mark in disagreements)
    return {
        'recall': fraction(caught, len(disagreements)) if errors_known else Measure(None),
        'precision': fraction(caught, len(flagged)) if all_flags_known else Measure(None),
        'review_load': (fraction(len(flagged) + len(questions) - len(scored), len(questions))
                        if all_flags_known else Measure(None)),
        'unflagged_disagreements': Measure(missed, denominator=len(known)) if known else Measure(None),
        'known_flag_coverage': fraction(len(known), len(scored)),
    }


def metrics(blocks, tolerance, repeat_scheduled):
    marks = [mark for block in blocks for mark in block.marks]
    questions = [mark for block in blocks for mark in block.questions]
    reviewed = [mark for mark in marks if mark.final is not None]
    revised = [mark for mark in reviewed if mark.proposal is not None]
    paired = [mark for mark in marks if mark.repeat is not None and mark.proposal is not None]
    return {
        'mark_units': mark_summary(marks, tolerance, kappa='linear_weighted_kappa'),
        'question_totals': mark_summary(questions, tolerance, kappa='qwk'),
        'paper_subtotals': mark_summary([block.total for block in blocks], tolerance, kappa='qwk'),
        'review': review_summary(questions, 'flagged'),
        'hard_flags': review_summary(questions, 'hard_flagged'),
        'repeat': {
            'exact': fraction(sum(mark.proposal == mark.repeat for mark in paired), len(paired)) if repeat_scheduled else Measure(None),
            'paired_coverage': fraction(len(paired), len(marks)) if repeat_scheduled else Measure(None),
        },
        'after_review': {
            'exact': fraction(sum(mark.final == mark.expected for mark in reviewed), len(reviewed)),
            'mae_marks': average([abs(mark.final - mark.expected) for mark in reviewed]),
            'override_rate': fraction(sum(mark.final != mark.proposal for mark in revised), len(revised)),
            'reviewed_coverage': fraction(len(reviewed), len(marks)) if reviewed else Measure(None),
            'failures_filled': Measure(len(reviewed) - len(revised), denominator=len(reviewed)) if reviewed else Measure(None),
        },
    }


def percentile_interval(values, confidence_level):
    values.sort()
    alpha = (1 - confidence_level) / 2
    return [values[max(0, ceil(alpha * len(values)) - 1)],
            values[min(len(values) - 1, ceil((1 - alpha) * len(values)) - 1)]]


def summarize(blocks, protocol, repeat_scheduled):
    tolerance = (Decimal(str(protocol['tolerance']['marks'])), 100 * Decimal(str(protocol['tolerance']['fraction_of_maximum'])))
    bootstrap = protocol['bootstrap']
    observed = metrics(blocks, tolerance, repeat_scheduled)
    samples = {(group, name): [] for group, values in observed.items() for name, value in values.items()
               if value.value is not None}
    if len(blocks) >= 2:
        strata = defaultdict(list)
        for block in blocks:
            strata[block.exam_version].append(block)
        rng = random.Random(bootstrap['seed'])
        for _ in range(bootstrap['samples']):
            trial = metrics([rng.choice(stratum) for stratum in strata.values() for _ in stratum], tolerance, repeat_scheduled)
            for (group, name), estimates in samples.items():
                value = trial[group][name].value
                if value is not None:
                    estimates.append(value)
    result = {'papers': len(blocks), 'questions': sum(len(block.questions) for block in blocks),
              'mark_units_count': sum(len(block.marks) for block in blocks)}
    for group, values in observed.items():
        result[group] = {}
        for name, value in values.items():
            valid = samples.get((group, name), [])
            result[group][name] = {
                'value': value.value, 'numerator': value.numerator, 'denominator': value.denominator,
                'interval_95': percentile_interval(valid, bootstrap['confidence_level']) if len(valid) >= 2 else None,
                'valid_resamples': len(valid),
            }
    return result
