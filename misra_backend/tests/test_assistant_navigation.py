"""Read-only assistant contract tests without a provider or private data."""
import unittest

from routers.assistant import NavigateRequest, _answer, _href


class AssistantNavigationTests(unittest.TestCase):
    def test_navigation_help_returns_only_relative_known_page(self):
        payload = NavigateRequest(question='My grading pause is stuck', route='grading',
                                  exam_id='exam-1', submission_id='paper-1')
        page, reply = _answer(payload)
        self.assertEqual(page, 'activity')
        self.assertIn('Activity', reply)
        self.assertEqual(_href(page, payload), 'activity.html')

    def test_submission_context_stays_on_evidence_pages(self):
        payload = NavigateRequest(question='check extraction', route='dashboard',
                                  exam_id='exam-1', submission_id='paper-1')
        page, _ = _answer(payload)
        self.assertEqual(page, 'extraction')
        self.assertEqual(_href(page, payload), 'extraction.html?exam_id=exam-1&submission_id=paper-1')

    def test_ids_reject_query_injection(self):
        with self.assertRaises(ValueError):
            NavigateRequest(question='help', exam_id='exam&admin=true')
