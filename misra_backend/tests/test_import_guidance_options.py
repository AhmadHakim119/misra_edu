import asyncio
import json
import unittest
from unittest.mock import patch
from fastapi import HTTPException
from tests import test_exam_setup as fixtures
from models import Question, RubricVersion, AnswerKeyVersion
from services.exam_setup_service import ConfirmImport
from services.rubric_version_service import get_effective_rubric
from routers import exam_setup

class ImportGuidanceOptionTests(unittest.TestCase):
    setUp=fixtures.ExamSetupTests.setUp
    tearDown=fixtures.ExamSetupTests.tearDown
    upload=fixtures.ExamSetupTests.upload
    draft=fixtures.ExamSetupTests.draft

    def test_explicit_continue_without_guidance_saves_only_unfinished_draft(self):
        job=self.draft()
        request=ConfirmImport(exact_scoring=True,questions=[dict(question_number='1',question_text='Explain the result.',max_score=3,allow_missing_basis=True)])
        result=exam_setup.confirm('e',job.id,request,self.db,self.user)
        question=self.db.get(Question,result['question_ids'][0])
        version=self.db.query(RubricVersion).filter_by(question_id=question.id).one()
        self.assertEqual(version.status,'draft')
        self.assertEqual(version.rubric_json['scoring_contract'],'needs_exact_scoring')
        self.assertEqual(result['deferred_question_ids'],[question.id])
        self.assertEqual(self.db.query(AnswerKeyVersion).filter_by(question_id=question.id).one().mode,'no_fixed_answer')
        with self.assertRaises(ValueError):get_effective_rubric(question,self.db)

    def test_missing_guidance_requires_explicit_choice(self):
        with self.assertRaises(ValueError):ConfirmImport(exact_scoring=True,questions=[dict(question_number='1',question_text='Explain.',max_score=3)])

    def test_legacy_mode_cannot_make_guidance_free_scoring_ready(self):
        with self.assertRaises(ValueError):ConfirmImport(questions=[dict(question_number='1',question_text='Explain.',max_score=3,multiple_choice=True,allow_missing_basis=True)])

    def test_ai_basis_is_a_reviewable_suggestion_and_creates_no_questions(self):
        job=self.draft()
        with patch('services.inference_service.generate_setup',return_value=json.dumps(dict(answer_key='Suggested worked answer',marking_guide='Suggested allocation',warnings=[]))):
            result=asyncio.run(exam_setup.suggest_import_basis('e',job.id,exam_setup.BasisSuggestionRequest(question_text='Explain.',max_score=3),self.db,self.user))
        self.assertTrue(result['requires_review'])
        self.assertEqual(result['source'],'ai_suggestion')
        self.assertEqual(self.db.query(Question).count(),0)

    def test_existing_answer_is_preserved_even_if_ai_returns_replacement(self):
        job=self.draft()
        with patch('services.inference_service.generate_setup',return_value=json.dumps(dict(answer_key='Different answer',marking_guide='New guide'))):
            result=asyncio.run(exam_setup.suggest_import_basis('e',job.id,exam_setup.BasisSuggestionRequest(question_text='Explain.',max_score=3,answer_key='Provided official answer'),self.db,self.user))
        self.assertEqual(result['answer_key'],'Provided official answer')

    def test_basis_suggestions_remain_institution_scoped(self):
        job=self.draft()
        with self.assertRaises(HTTPException) as error:asyncio.run(exam_setup.suggest_import_basis('e',job.id,exam_setup.BasisSuggestionRequest(question_text='Explain.',max_score=3),self.db,self.other))
        self.assertEqual(error.exception.status_code,404)
