import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'compare-grading-workflows.py'
GRADES = 'paper_id,question_id,criterion_id,run,points,max_points,wall_seconds,teacher_seconds,final_points\n'
ANSWERS = ('paper_id,question_id,transcription,language,handwriting,question_type,'
           'answer_present,transcription_verified\n')
OBSERVED = 'paper_id,question_id,mapped_question_id,transcription,flagged,extracted\n'


class WorkflowBenchmarkTests(unittest.TestCase):
    def run_study(self, files, **optional_files):
        with TemporaryDirectory() as folder:
            arguments = [sys.executable, str(SCRIPT)]
            for name, data in {**files, **optional_files}.items():
                path = Path(folder) / (name + '.csv')
                path.write_text(data, encoding='utf-8')
                arguments.extend(('--' + name.replace('_', '-'), str(path)))
            return subprocess.run(arguments, capture_output=True, text=True, check=False)

    def study(self):
        anchor = GRADES + 'p,1,c,1,1,2,100,100,\np,2,c,1,0,2,100,100,\n'
        second = GRADES + 'p,1,c,1,2,2,,,\np,2,c,1,0,2,,,\n'
        misra = GRADES + 'p,1,c,1,,2,90,60,1\np,2,c,1,1,2,90,60,0\np,2,c,2,1,2,,,\n'
        return {'teacher_a': anchor, 'teacher_b': second, 'reference': anchor,
                'chatbot': anchor, 'misra': misra}

    def test_comparison_counts_unmapped_extraction_and_verified_blank_insertions(self):
        result = self.run_study(self.study(),
            answers=ANSWERS + 'p,1,water,English,messy,short,true,true\np,2,,Arabic,neat,short,false,true\n',
            misra_observations=OBSERVED + 'p,1,,water,true,true\np,2,2,ghost,false,true\n',
            misra_operations='paper_id,status,cost_usd\np,completed,0.01\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['teacher_vs_teacher']['criteria']['exact_agreement_all_expected'], .5)
        self.assertEqual(report['pitch']['teacher_a_vs_teacher_b_criterion_agreement'], .5)
        misra = report['misra']
        self.assertEqual(misra['reading']['extracted_answers'], 1)
        self.assertEqual(misra['reading']['missed_answers'], 0)
        self.assertEqual(misra['reading']['mapping_accuracy_among_extracted'], 0)
        self.assertEqual(misra['reading']['false_extractions_on_blank_answers'], 1)
        self.assertEqual(misra['reading']['word_error_rate'], 1)
        self.assertEqual(misra['review']['flag_recall'], 0)
        self.assertEqual(misra['review']['flag_recall_including_missing'], .5)
        self.assertEqual(misra['review']['known_unflagged_wrong_answers'], 1)
        self.assertEqual(misra['missing_proposals_filled_by_instructor'], 1)
        self.assertEqual(misra['override_rate'], 1)
        self.assertEqual(misra['paired_time_savings']['median_active_seconds_saved'], 40)
        self.assertEqual(misra['repeat_pairs'], 1)
        self.assertEqual(misra['operations']['mean_recorded_cost_usd'], .01)

    def test_missing_optional_audit_stays_unreported(self):
        result = self.run_study(self.study())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)['pitch']['misra']['flag_recall'])

    def test_incomplete_teacher_reference_is_rejected(self):
        files = self.study()
        files['teacher_b'] = GRADES + 'p,1,c,1,2,2,,,\n'
        result = self.run_study(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Both independent teachers', result.stderr)
