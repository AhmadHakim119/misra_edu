import csv
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


EVAL = Path(__file__).resolve().parents[2] / 'eval'
sys.path.insert(0, str(EVAL))
try:
    import compare
    import run_baseline
    from agreement_metrics import Mark, weighted_kappa
    from study_io import PROTOCOL, read_json, sha256
finally:
    sys.path.remove(str(EVAL))


class PreregisteredWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.protocol = read_json(PROTOCOL)
        self.cases = read_json(EVAL / 'fixtures' / 'synthetic_cases.json')

    def test_provider_payload_contains_only_academic_context(self):
        request = run_baseline.make_request(self.cases[0], 'fixed prompt', 'synthetic',
                                            self.protocol['provider_settings'], 'openai')
        self.assertEqual(len(request['messages']), 2)
        self.assertEqual(request['messages'][0]['content'], 'fixed prompt')
        academic = json.loads(request['messages'][1]['content'])
        self.assertEqual(set(academic), {'text', 'answer_key', 'max_score', 'score_step',
                                         'criteria', 'marking_policy', 'student_answer'})
        self.assertEqual(academic['student_answer'], self.cases[0]['student_text'])

    def test_live_command_refuses_without_explicit_transcription_approval(self):
        argv = ['run_baseline.py', '--live', '--cohort-root', 'unused', '--output', 'unused']
        with (patch.object(sys, 'argv', argv), patch.object(run_baseline, 'registered_commit', return_value='test'),
              patch.object(run_baseline, 'frozen_cases', return_value=self.cases),
              patch.object(run_baseline, 'live_provider') as provider,
              patch.object(sys, 'stderr')):
            with self.assertRaises(SystemExit) as exit_result:
                run_baseline.main()
            self.assertEqual(exit_result.exception.code, 2)
            provider.assert_not_called()

    def test_raw_response_written_before_parsing_and_repeat_keeps_failure(self):
        with TemporaryDirectory() as folder:
            output = Path(folder)
            original_parse = run_baseline.parse_proposal

            def verify_written(body, question):
                last = json.loads((output / 'raw.jsonl').read_text(encoding='utf-8').splitlines()[-1])
                self.assertEqual(last['event'], 'response')
                self.assertEqual(last['raw_body'], body)
                return original_parse(body, question)

            with patch.object(run_baseline, 'parse_proposal', side_effect=verify_written):
                counts = run_baseline.run_batch(self.cases, output, self.protocol, 'fixed prompt', 'fake',
                                                'synthetic-fixture', run_baseline.fake_provider, 'test-commit', True)
            self.assertEqual(counts, {'1': {'scored': 3, 'failed': 1}, '2': {'scored': 4, 'failed': 0}})
            with (output / 'grades.csv').open(newline='', encoding='utf-8') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[2]['points'], '0')
            self.assertEqual(rows[3]['points'], '')
            self.assertEqual(rows[7]['points'], '1')
            events = [json.loads(line) for line in (output / 'raw.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual(len(events), 16)
            for index in range(0, 8, 2):
                self.assertEqual(events[index]['request'], events[index + 8]['request'])
            self.assertEqual(read_json(output / 'completion.json')['raw_sha256'], sha256(output / 'raw.jsonl'))

    def test_format_and_credit_contract_errors_are_rejected(self):
        case = deepcopy(self.cases[0])
        case['fake_responses'][0]['criteria'][0]['points'] = 0.5
        _, body, _ = run_baseline.fake_provider({'model': 'synthetic'}, case, 1)
        with self.assertRaisesRegex(ValueError, 'binary_criterion'):
            run_baseline.parse_proposal(body, case['question'])
        case['fake_responses'][0] = {'raw_content': '{"criteria":[],"score":0,"score":1,"needs_review":true}'}
        _, body, _ = run_baseline.fake_provider({'model': 'synthetic'}, case, 1)
        with self.assertRaisesRegex(ValueError, 'invalid_or_incomplete_response'):
            run_baseline.parse_proposal(body, case['question'])

    def test_three_arms_preserve_zero_missing_review_and_repeat_denominators(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            baseline = root / 'baseline'
            baseline.mkdir()
            run_baseline.run_batch(self.cases, baseline, self.protocol, 'fixed prompt', 'fake', 'synthetic-fixture',
                                   run_baseline.fake_provider, 'test-commit', True)
            compare.synthetic_exports(root)
            references = compare.read_grades(root / 'reference.csv')
            arms = {'misra_no_rag': compare.read_grades(root / 'misra_no_rag.csv'),
                    'misra_bm25': compare.read_grades(root / 'misra_bm25.csv'),
                    'gpt': compare.read_grades(baseline / 'grades.csv')}
            self.protocol['bootstrap']['samples'] = 40
            report = compare.compare(self.protocol, references, arms, synthetic=True)
            self.assertNotIn('teacher_a_vs_teacher_b', report['arms'])
            gpt = report['arms']['gpt']['pooled']
            self.assertEqual(gpt['question_totals']['exact_all_expected']['value'], 0.75)
            self.assertEqual(gpt['question_totals']['exact_scored_only']['value'], 1)
            self.assertEqual(gpt['question_totals']['failure_rate']['value'], 0.25)
            self.assertEqual(gpt['repeat']['exact']['value'], 2 / 3)
            self.assertEqual(gpt['after_review']['exact']['value'], None)
            no_rag = report['arms']['misra_no_rag']['pooled']
            self.assertEqual(no_rag['review']['unflagged_disagreements']['value'], 1)
            self.assertEqual(no_rag['review']['recall']['value'], 0)
            self.assertEqual(no_rag['after_review']['exact']['value'], 1)
            self.assertEqual(no_rag['after_review']['override_rate']['value'], 1)
            self.assertEqual(no_rag['after_review']['failures_filled']['value'], 1)
            self.assertIsNone(no_rag['repeat']['exact']['value'])
            self.assertEqual(report['arms']['misra_bm25']['pooled']['review']['precision']['value'], 0.5)
            self.assertIsNotNone(no_rag['question_totals']['exact_all_expected']['interval_95'])
            self.assertEqual(no_rag['question_totals']['exact_all_expected']['valid_resamples'], 40)
            self.assertIsNone(report['arms']['gpt']['F24']['mark_units']['exact_all_expected']['interval_95'])
            self.assertEqual(report, compare.compare(self.protocol, references, arms, synthetic=True))
            self.assertIn('NOT real evaluation results', compare.markdown(report))
            optional = compare.compare(self.protocol, references, arms, synthetic=True, teacher_b=references)
            self.assertIn('teacher_a_vs_teacher_b', optional['arms'])

    def test_all_full_subtotals_have_undefined_kappa(self):
        marks = [Mark(Decimal('2'), Decimal('2'), Decimal('2')), Mark(Decimal('1'), Decimal('1'), Decimal('1'))]
        self.assertIsNone(weighted_kappa(marks, quadratic=True).value)
        self.assertIsNone(weighted_kappa(marks, quadratic=False).value)

    def test_failed_row_with_numeric_zero_is_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'grades.csv'
            path.write_text('paper_id,question_id,criterion_id,run,points,max_points,status\n'
                            'paper,question,question_total,1,0,1,failed\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'treats a failure as a mark'):
                compare.read_grades(path)
