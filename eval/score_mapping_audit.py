"""Score a human-annotated scan mapping audit without loading student work."""

import argparse
import csv
import json
from pathlib import Path


FIELDS = ('paper_id', 'evidence_id', 'mapped_question_id_by_system',
          'correct_question_id_by_human', 'human_status', 'notes')
STATUSES = {'', 'answer', 'missed', 'not_answer', 'unclear'}


def score(path: Path) -> dict:
    seen = set()
    reviewed_papers = set()
    counts = dict(correct=0, wrong=0, unmapped=0, missed=0,
                  false_extraction=0, reviewed_non_answers=0, unclear=0, unreviewed=0)
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.DictReader(stream)
        if rows.fieldnames != list(FIELDS):
            raise ValueError('Use the mapping audit CSV header unchanged.')
        for number, row in enumerate(rows, 2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f'Row {number} has the wrong number of columns.')
            paper, evidence, mapped, expected, status, _ = (row[name].strip() for name in FIELDS)
            if not paper or not evidence or (paper, evidence) in seen or status not in STATUSES:
                raise ValueError(f'Row {number} has missing or duplicate identifiers, or an invalid status.')
            seen.add((paper, evidence))
            if bool(expected) != (status in {'answer', 'missed'}) or (status == 'missed' and mapped):
                raise ValueError(f'Row {number} has a human label that conflicts with its audit status.')
            if status:
                reviewed_papers.add(paper)
            if not status:
                counts['unreviewed'] += 1
            elif status in {'unclear', 'missed'}:
                counts[status] += 1
            elif status == 'not_answer':
                counts['false_extraction' if mapped else 'reviewed_non_answers'] += 1
            else:
                outcome = 'unmapped' if not mapped else 'correct' if mapped == expected else 'wrong'
                counts[outcome] += 1
    extracted = counts['correct'] + counts['wrong'] + counts['unmapped']
    expected = extracted + counts['missed']
    return {**counts, 'papers_reviewed': len(reviewed_papers), 'expected_evidence_units': expected,
            'mapping_agreement_all_expected': counts['correct'] / expected if expected else None,
            'mapping_agreement_among_extracted': counts['correct'] / extracted if extracted else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('audit', type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.audit), indent=2))


if __name__ == '__main__':
    main()
