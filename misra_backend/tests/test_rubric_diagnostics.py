import json
import unittest
from unittest.mock import patch
from services.rubric_service import _exact_draft,suggest_rubric,RubricDraftError
from schemas.rubric_v2 import RubricPolicy

class RubricDiagnosticTests(unittest.TestCase):
    def response(self,second):
        return json.dumps({'criteria':[{'title':'Method','description':'Uses the correct formula','points':2},{'title':'Result','description':'Obtains the correct result','points':second}]})
    def test_mismatch_exposes_valid_criteria_and_exact_difference(self):
        with self.assertRaises(RubricDraftError) as result:_exact_draft(self.response(2.5),4,RubricPolicy(),None,None)
        issue=result.exception.diagnostics
        self.assertEqual(issue['code'],'criterion_total_mismatch')
        self.assertEqual(issue['criterion_total'],4.5)
        self.assertEqual(issue['max_score'],4)
        self.assertEqual(issue['difference'],.5)
        self.assertEqual([c['points'] for c in issue['criteria']],[2,2.5])
    def test_automatic_retry_sees_the_actual_rejected_proposal(self):
        bad=self.response(2.5)
        with patch('services.rubric_service.generate',side_effect=[bad,self.response(2)]) as generate:
            rubric=suggest_rubric('Calculate work','Physics',4,'en',answer_key='Correct working and result',exact_scoring=True)
        self.assertEqual(sum(c.points for c in rubric.criteria),4)
        retry=generate.call_args_list[1].kwargs['contents']
        self.assertIn(bad,retry)
        self.assertIn('recalculate',retry)
        self.assertEqual(generate.call_count,2)
    def test_second_mismatch_returns_latest_proposal_for_review(self):
        with patch('services.rubric_service.generate',side_effect=[self.response(2.5),self.response(3)]):
            with self.assertRaises(RubricDraftError) as result:suggest_rubric('Calculate work','Physics',4,'en',exact_scoring=True)
        self.assertEqual(result.exception.diagnostics['criterion_total'],5)
        self.assertEqual(result.exception.diagnostics['criteria'][1]['points'],3)


CLINIC_GUIDE = """(A) Marking (1.5 pts): 0.5 correct layering (each layer uses only the services of the layer(s) below); 0.5 sensible
components in each layer; 0.5 correct placement of the external services and clear connections between
components.

(B) Marking (1.5 pts): 0.75 per point, for a clear decision plus a justification linked to the scenario."""

class InitialMarkingGuideTests(unittest.TestCase):
    def test_wrapped_guide_keeps_five_explicit_allocations(self):
        from services.rubric_repair_contract import repair_contract
        contract=repair_contract(CLINIC_GUIDE)
        self.assertEqual(contract['max_score'],3)
        self.assertEqual([row['points'] for row in contract['criteria']],[.5,.5,.5,.75,.75])
        self.assertIn('layer(s) below',contract['criteria'][0]['title'])
        self.assertIn('clear connections between components',contract['criteria'][2]['title'])

    def draft(self, responses, **kwargs):
        with patch('services.rubric_service.generate',side_effect=responses) as generate:
            result=suggest_rubric('Question 3: Draw layers and justify database and peak decisions.', 'Architecture',3,'en',exact_scoring=True,**kwargs)
        return result,generate

    def response(self, wrong=False):
        from services.rubric_repair_contract import repair_contract
        rows=repair_contract(CLINIC_GUIDE)['criteria']
        if wrong:
            rows[0]['points']=.75;rows[3]['points']=.5
        return json.dumps({'criteria':[dict(row,description='Evaluate '+row['title']) for row in rows]})

    def test_initial_import_proposal_enforces_guide_without_teacher_retyping_it(self):
        current=dict(scoring_contract='needs_exact_scoring',criteria=[dict(title='Expected answer and reasoning',description=CLINIC_GUIDE,points=3)])
        result,generate=self.draft([self.response()],current_rubric=current)
        self.assertEqual([row.points for row in result.criteria],[.5,.5,.5,.75,.75])
        self.assertIn('ALLOCATION CONTRACT',generate.call_args.kwargs['contents'])
        self.assertEqual(generate.call_count,1)

    def test_initial_wrong_distribution_is_retried_even_when_total_is_correct(self):
        current=dict(scoring_contract='needs_exact_scoring',criteria=[dict(description=CLINIC_GUIDE,points=3)])
        result,generate=self.draft([self.response(wrong=True),self.response()],current_rubric=current)
        self.assertEqual([row.points for row in result.criteria],[.5,.5,.5,.75,.75])
        self.assertEqual(generate.call_count,2)

    def test_marking_guide_in_reference_answer_is_also_enforced(self):
        result,generate=self.draft([self.response()],answer_key=CLINIC_GUIDE)
        self.assertEqual([row.points for row in result.criteria],[.5,.5,.5,.75,.75])

    def test_complete_answer_key_does_not_append_next_part_to_criterion_title(self):
        from services.rubric_repair_contract import repair_contract
        full=CLINIC_GUIDE.replace('\n\n(B) Marking', '\n\n(B) Justify the database and morning peak decisions.\nModel Answer:\nUse separate databases and autoscaling.\nMarking')
        contract=repair_contract(full)
        self.assertEqual([row['points'] for row in contract['criteria']],[.5,.5,.5,.75,.75])
        self.assertNotIn('Justify',contract['criteria'][2]['title'])
