import unittest
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from models import AuditLog
from services.login_security_service import record_login_attempt
from tests import test_course_materials as fixtures


class LoginBudgetTests(unittest.TestCase):
    setUp = fixtures.CourseMaterialTests.setUp
    tearDown = fixtures.CourseMaterialTests.tearDown

    def test_login_checks_unknown_password_and_stops_hashing_when_limited(self):
        from fastapi import Request, Response
        from unittest.mock import patch
        from routers.auth import login
        from schemas.auth_input import LoginRequest
        request = Request({'type':'http','method':'POST','client':('synthetic-ip',1),'headers':[]})
        payload = LoginRequest(email='unknown@example.edu',password='synthetic-password')
        with patch('routers.auth.dummy_password_hash',return_value='dummy-hash'), \
             patch('routers.auth.verify_password',return_value=False) as check:
            for _ in range(10):
                with self.assertRaises(HTTPException) as error:
                    login(payload,request,Response(),self.db)
                self.assertEqual(error.exception.status_code,401)
            check.assert_called_with('synthetic-password','dummy-hash')
            with self.assertRaises(HTTPException) as error:
                login(payload,request,Response(),self.db)
            self.assertEqual(error.exception.status_code,429)
            self.assertEqual(check.call_count,10)

    def test_email_budget_applies_across_addresses_and_persists_privately(self):
        for n in range(10):
            record_login_attempt(self.db, 'synthetic@example.invalid', str(n))
        with self.assertRaises(HTTPException) as error:
            record_login_attempt(self.db, 'synthetic@example.invalid', 'new-address')
        self.assertEqual(error.exception.status_code, 429)
        self.assertEqual(error.exception.headers['Retry-After'], '900')
        self.assertNotIn('synthetic@example.invalid', str(self.db.query(AuditLog).first().extra_data))

    def test_ip_budget_applies_across_unknown_accounts(self):
        for n in range(50):
            record_login_attempt(self.db, f'{n}@example.invalid', 'synthetic-ip')
        with self.assertRaises(HTTPException) as error:
            record_login_attempt(self.db, 'another@example.invalid', 'synthetic-ip')
        self.assertEqual(error.exception.status_code, 429)

    def test_expired_budget_releases_sign_in(self):
        for _ in range(10):
            record_login_attempt(self.db, 'synthetic@example.invalid', 'synthetic-ip')
        self.db.query(AuditLog).update({AuditLog.created_at:datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(minutes=16)})
        self.db.commit()
        record_login_attempt(self.db, 'synthetic@example.invalid', 'synthetic-ip')


class ResponseHeaderTests(unittest.TestCase):
    def test_public_bundles_revalidate_but_workspace_html_is_not_cached(self):
        from fastapi.testclient import TestClient
        from main import app

        with TestClient(app) as client:
            for path in ('/app/workspace-shell.js', '/app/ledger.css'):
                with self.subTest(path=path):
                    first = client.get(path)
                    self.assertEqual(first.status_code, 200)
                    self.assertEqual(first.headers['cache-control'], 'public, no-cache')
                    repeated = client.get(path, headers={'If-None-Match': first.headers['etag']})
                    self.assertEqual(repeated.status_code, 304)
                    self.assertEqual(repeated.headers['cache-control'], 'public, no-cache')
                    self.assertEqual(repeated.content, b'')
            for path in ('/app/reset-password.html', '/app/workspace-template.html', '/app/missing.js'):
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).headers['cache-control'], 'no-store, max-age=0')

    def test_only_successful_source_pdfs_allow_same_origin_framing(self):
        from fastapi import FastAPI, Response
        from fastapi.testclient import TestClient
        from main import prevent_sensitive_page_caching
        app = FastAPI()
        app.middleware('http')(prevent_sensitive_page_caching)
        @app.get('/api/materials/{material}/versions/{version}/document')
        def document(material: str, version: str):
            if version == 'html':
                return Response('<html>Synthetic</html>', media_type='text/html')
            if version == 'missing':
                return Response(b'%PDF-synthetic', media_type='application/pdf', status_code=404)
            return Response(b'%PDF-synthetic', media_type='application/pdf', status_code=206 if version == 'range' else 200)
        @app.get('/api/unrelated-pdf')
        def unrelated():
            return Response(b'%PDF-synthetic', media_type='application/pdf')
        with TestClient(app) as client:
            for version in ('pdf', 'range'):
                with self.subTest(version=version):
                    result = client.get(f'/api/materials/synthetic/versions/{version}/document')
                    self.assertEqual(result.headers['X-Frame-Options'], 'SAMEORIGIN')
                    self.assertIn("frame-ancestors 'self'", result.headers['Content-Security-Policy'])
                    self.assertIn('no-store', result.headers['Cache-Control'])
                    self.assertEqual(result.headers['X-Content-Type-Options'], 'nosniff')
            for path in ('/api/materials/synthetic/versions/html/document',
                         '/api/materials/synthetic/versions/missing/document', '/api/unrelated-pdf'):
                with self.subTest(path=path):
                    result = client.get(path)
                    self.assertEqual(result.headers['X-Frame-Options'], 'DENY')
                    self.assertIn("frame-ancestors 'none'", result.headers['Content-Security-Policy'])

    def test_sensitive_responses_and_reset_links_have_protective_headers(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from main import prevent_sensitive_page_caching
        app = FastAPI()
        app.middleware('http')(prevent_sensitive_page_caching)
        @app.get('/api/synthetic')
        def synthetic():
            return {'synthetic':True}
        with TestClient(app) as client:
            result = client.get('/api/synthetic')
        self.assertEqual(result.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(result.headers['X-Frame-Options'], 'DENY')
        self.assertEqual(result.headers['Referrer-Policy'], 'no-referrer')
        self.assertIn("frame-ancestors 'none'", result.headers['Content-Security-Policy'])
        self.assertIn('no-store', result.headers['Cache-Control'])
