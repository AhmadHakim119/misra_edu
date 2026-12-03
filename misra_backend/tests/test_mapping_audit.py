import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / 'eval' / 'score_mapping_audit.py'
HEADER = ('paper_id,evidence_id,mapped_question_id_by_system,'
          'correct_question_id_by_human,human_status,notes\n')


class MappingAuditTests(unittest.TestCase):
    def run_audit(self, data):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'audit.csv'
            path.write_text(HEADER + data, encoding='utf-8')
            return subprocess.run([sys.executable, str(SCRIPT), str(path)],
                                  capture_output=True, text=True)

    def test_extraction_and_assignment_failures_remain_in_the_denominator(self):
        result = self.run_audit('p,1,Q1,Q1,answer,\np,2,Q1,Q2,answer,\n'
                                'p,3,,Q3,answer,\np,4,,Q3,missed,\n'
                                'p,5,Q2,,not_answer,\nq,1,Q1,,,\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['expected_evidence_units'], 4)
        self.assertEqual(report['mapping_agreement_all_expected'], 0.25)
        self.assertAlmostEqual(report['mapping_agreement_among_extracted'], 1 / 3)
        self.assertEqual(report['false_extraction'], 1)
        self.assertEqual(report['papers_reviewed'], 1)
        self.assertEqual(report['unreviewed'], 1)

    def test_pending_annotations_are_unavailable(self):
        result = self.run_audit('p,1,Q1,,,\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)['mapping_agreement_all_expected'])

    def test_rejects_duplicate_evidence_and_inconsistent_miss(self):
        for rows in ('p,1,Q1,Q1,answer,\np,1,Q1,Q1,answer,\n', 'p,1,Q1,Q2,missed,\n'):
            with self.subTest(rows=rows):
                self.assertNotEqual(self.run_audit(rows).returncode, 0)
