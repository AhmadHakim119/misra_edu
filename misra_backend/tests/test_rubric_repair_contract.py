import json
import unittest
from unittest.mock import patch
from services.rubric_repair_contract import repair_contract
from services.rubric_service import suggest_rubric,RubricDraftError

INSTRUCTIONS="""Model Answer:
Multi-tenant: efficient resource use and simpler maintenance, but weaker isolation and limited customisation.
Multi-instance: stronger isolation and customisation, but higher resource and operational costs.
Recommend multi-instance or a justified alternative.
Marking (2 pts): 0.75 multi-tenant pros/cons, 0.75 multi-instance pros/cons, 0.5 justified recommendation."""

MULTIPART_INSTRUCTIONS="""Question 2: Answer the following questions (4 points – 2 points each)
1. Explain TWO trade-offs between non-functional quality attributes and give an example for each.
Model Answer: security versus usability; maintainability versus performance. Accept any valid pair.
Marking (2 pts): 1.0 per trade-off (0.5 explanation + 0.5 example). Accept any valid pair of conflicting attributes.
2. Compare multi-tenant and multi-instance databases and justify a recommendation.
"""+INSTRUCTIONS

class RubricRepairContractTests(unittest.TestCase):
    def reply(self,rows):
        return json.dumps({'criteria':[dict(title=title,description='Evaluate '+title,points=points) for title,points in rows]})
    def requested(self):return [('multi-tenant pros/cons',.75),('multi-instance pros/cons',.75),('justified recommendation',.5)]
    def test_numbered_marking_sections_are_not_whole_question_headings(self):
        guide=('Question 1: Marking (2 pts): 1.0 per trade-off (0.5 explanation + 0.5 example). Accept any valid pair of conflicting attributes.\n'
               'Question 2: Marking (2 pts): 0.75 multi-tenant pros/cons, 0.75 multi-instance pros/cons, 0.5 justified recommendation.')
        contract=repair_contract(guide)
        self.assertEqual(contract['max_score'],4)
        self.assertEqual([row['points'] for row in contract['criteria']],[.5,.5,.5,.5,.75,.75,.5])
        self.assertEqual(repair_contract('Question 2: Answer the following questions (4 points – 2 points each)\n'+guide),contract)
        current={'scoring_contract':'needs_exact_scoring','criteria':[{'description':guide,'points':4}]}
        reply=self.reply([(row['title'],row['points']) for row in contract['criteria']])
        with patch('services.rubric_service.generate',return_value=reply) as ai:
            result=suggest_rubric('Answer the following questions (4 points – 2 points each)','SE',4,'en',current_rubric=current,exact_scoring=True)
        self.assertEqual([row.points for row in result.criteria],[.5,.5,.5,.5,.75,.75,.5])
        ai.assert_called_once()

    def test_next_numbered_section_label_does_not_contaminate_flat_criterion(self):
        guide='Question 1: Marking (2 pts): 1 explanation, 1 example.\nQuestion 2: Marking (2 pts): 1 method, 1 result.'
        contract=repair_contract(guide)
        self.assertEqual(contract['max_score'],4)
        self.assertEqual([row['title'] for row in contract['criteria']],['explanation','example','method','result'])

    def test_full_two_part_question_keeps_four_marks(self):
        contract=repair_contract(MULTIPART_INSTRUCTIONS)
        self.assertEqual(contract['max_score'],4)
        self.assertEqual([part['max_score'] for part in contract['parts']],[2,2])
        self.assertEqual([c['points'] for c in contract['criteria']],[.5,.5,.5,.5,.75,.75,.5])
        self.assertEqual([c['title'] for c in contract['criteria'][:4]],['trade-off 1 explanation','trade-off 1 example','trade-off 2 explanation','trade-off 2 example'])
    def test_formatted_html_entities_do_not_change_part_totals(self):
        formatted=MULTIPART_INSTRUCTIONS.replace('Marking (2 pts):','**Marking (2 pts):**').replace('1.0 per','&#x31;.0 per').replace('0.75','&#x30;.75')
        self.assertEqual(repair_contract(formatted)['max_score'],4)
        self.assertEqual(len(repair_contract(formatted)['criteria']),7)
    def test_multiple_marking_sections_sum_without_question_heading(self):
        self.assertEqual(repair_contract(MULTIPART_INSTRUCTIONS.split('\n',1)[1])['max_score'],4)
    def test_incomplete_parts_cannot_silently_shrink_question_total(self):
        with self.assertRaisesRegex(ValueError,'question heading states 4'):
            repair_contract('Question 2: Answer both parts (4 points)\n'+INSTRUCTIONS)
    def test_ai_keeps_both_parts_and_repairs_unnecessary_category_splits(self):
        old=[('Trade-off 1 explanation',.5),('Trade-off 1 example',.5),('Trade-off 2 explanation',.5),('Trade-off 2 example',.5),('Multi-tenant advantages',.38),('Multi-tenant disadvantages',.37),('Multi-instance advantages',.38),('Multi-instance disadvantages',.37),('Recommendation',.5)]
        contract=repair_contract(MULTIPART_INSTRUCTIONS)
        expected=[(row['title'],row['points']) for row in contract['criteria']]
        with patch('services.rubric_service.generate',side_effect=[self.reply(old),self.reply(expected)]):
            result=suggest_rubric('Full two-part question','SE',4,'en',exact_scoring=True,repair_instructions=MULTIPART_INSTRUCTIONS,repair_mode='replace')
        self.assertEqual(result.max_score,4)
        self.assertEqual([c.points for c in result.criteria],[.5,.5,.5,.5,.75,.75,.5])
    def test_extracts_three_requested_groups_without_splitting(self):
        contract=repair_contract(INSTRUCTIONS)
        self.assertEqual(contract['max_score'],2)
        self.assertEqual([(c['title'],c['points']) for c in contract['criteria']],self.requested())
    def test_replace_removes_old_question_and_criterion_scope(self):
        with patch('services.rubric_service.generate',return_value=self.reply(self.requested())) as ai:
            result=suggest_rubric('Trade-off 1 explanation and examples','Software engineering',2,'en',current_rubric={'criteria':[{'id':'old','title':'Trade-off 1 explanation','description':'Old trade-offs','points':4}]},criterion_cues=[{'id':'old','title':'Trade-off 1 explanation','description':'Old trade-offs','points':4}],exact_scoring=True,repair_instructions=INSTRUCTIONS,repair_mode='replace')
        self.assertEqual([c.points for c in result.criteria],[.75,.75,.5])
        prompt=ai.call_args.kwargs['contents']
        self.assertNotIn('Trade-off 1 explanation',prompt)
        self.assertIn('ALLOCATION CONTRACT',prompt)
    def test_split_allocations_are_rejected_and_repaired(self):
        split=[('Multi-tenant advantages',.38),('Multi-tenant disadvantages',.37),('Multi-instance advantages',.38),('Multi-instance disadvantages',.37),('Recommendation',.5)]
        with patch('services.rubric_service.generate',side_effect=[self.reply(split),self.reply(self.requested())]) as ai:
            result=suggest_rubric('Original question','SE',2,'en',exact_scoring=True,repair_instructions=INSTRUCTIONS,repair_mode='replace')
        self.assertEqual(len(result.criteria),3)
        self.assertEqual([c.points for c in result.criteria],[.75,.75,.5])
        self.assertIn('do not add old criteria or split',ai.call_args.kwargs['contents'])
    def test_total_change_requires_explicit_matching_proposal_request(self):
        with patch('services.rubric_service.generate') as ai:
            with self.assertRaisesRegex(RubricDraftError,'Confirm the intended total'):
                suggest_rubric('Original 4-mark question','SE',4,'en',exact_scoring=True,repair_instructions=INSTRUCTIONS,repair_mode='replace')
            ai.assert_not_called()
    def test_inconsistent_instruction_allocations_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'do not add up'):repair_contract('Marking (2 pts): 1 method, 2 result.')


class RepairPreviewRouteTests(unittest.TestCase):
    def draft(self):
        from tests.test_assessment_guide import AssessmentGuideTests
        return AssessmentGuideTests.draft(self)
    def setUp(self):
        from tests.test_assessment_guide import AssessmentGuideTests
        AssessmentGuideTests.setUp(self)
    def tearDown(self):
        from tests.test_assessment_guide import AssessmentGuideTests
        AssessmentGuideTests.tearDown(self)
    def test_two_mark_replacement_preview_keeps_saved_four_mark_draft(self):
        from tests.test_assessment_guide import AssessmentGuideTests
        from routers.rubric_versions import preview_question_rubric
        from schemas.rubric_input import ExistingQuestionRubricSuggestionRequest
        draft=AssessmentGuideTests.correction(self)
        document=dict(draft.rubric_json)
        document['max_score']=4
        document['criteria']=[dict(document['criteria'][0],points=4)]
        draft.rubric_json=document;self.q.max_score=4;self.db.commit()
        rows=repair_contract(INSTRUCTIONS)['criteria']
        response=json.dumps({'criteria':[dict(row,description='Evaluate '+row['title']) for row in rows]})
        with patch('services.rubric_service.generate',return_value=response):
            result=preview_question_rubric('q',ExistingQuestionRubricSuggestionRequest(repair_instructions=INSTRUCTIONS,repair_mode='replace',preview_question=dict(text='Old question with other parts',max_score=2,language='en')),self.db,self.user)
        self.assertEqual(result['rubric']['max_score'],2)
        self.assertEqual([row['points'] for row in result['rubric']['criteria']],[.75,.75,.5])
        self.db.refresh(self.q);self.db.refresh(draft)
        self.assertEqual(self.q.max_score,4)
        self.assertEqual(draft.rubric_json['max_score'],4)

    def test_four_mark_multipart_preview_preserves_saved_total(self):
        from tests.test_assessment_guide import AssessmentGuideTests
        from routers.rubric_versions import preview_question_rubric
        from schemas.rubric_input import ExistingQuestionRubricSuggestionRequest
        draft=AssessmentGuideTests.correction(self)
        draft.rubric_json={**draft.rubric_json,'max_score':4,'criteria':[dict(draft.rubric_json['criteria'][0],points=4)]}
        self.q.max_score=4;self.db.commit()
        rows=repair_contract(MULTIPART_INSTRUCTIONS)['criteria']
        response=json.dumps({'criteria':[dict(row,description='Evaluate '+row['title']) for row in rows]})
        with patch('services.rubric_service.generate',return_value=response):
            result=preview_question_rubric('q',ExistingQuestionRubricSuggestionRequest(repair_instructions=MULTIPART_INSTRUCTIONS,repair_mode='replace',preview_question=dict(text='Two parts',max_score=4,language='en')),self.db,self.user)
        self.assertEqual(result['rubric']['max_score'],4)
        self.assertEqual(len(result['rubric']['criteria']),7)
        self.db.refresh(self.q)
        self.assertEqual(self.q.max_score,4)
