import hashlib
import hmac
import json
import tempfile
import unittest
import uuid
from pathlib import Path

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from lab_app.github_webhook_api import create_github_webhook_router
    FASTAPI_AVAILABLE = True
except ImportError:
    FastAPI = None
    TestClient = None
    create_github_webhook_router = None
    FASTAPI_AVAILABLE = False

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.state_store import SQLiteStateStore


@unittest.skipUnless(FASTAPI_AVAILABLE, "FastAPI optional dependency is not installed")
class GitHubWebhookAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "api.db")
        self.secret = "fastapi-webhook-secret-with-at-least-32-characters"
        ingress = GitHubWebhookIngress(
            webhook_secret=self.secret, state_store=self.store,
            tenant_resolver=lambda repo: "tenant-a" if repo == "acme/project" else None)
        app = FastAPI()
        app.include_router(create_github_webhook_router(ingress))
        self.client = TestClient(app)
        self.delivery = str(uuid.uuid4())
        self.body = json.dumps({
            "repository": {"full_name": "acme/project"},
            "action": "opened", "number": 2,
        }).encode()

    def tearDown(self):
        self.temp.cleanup()

    def headers(self, body=None, delivery=None, event="pull_request", signature=None):
        payload = body if body is not None else self.body
        digest = hmac.new(self.secret.encode(), payload, hashlib.sha256).hexdigest()
        return {
            "x-hub-signature-256": signature or "sha256=" + digest,
            "x-github-delivery": delivery or self.delivery,
            "x-github-event": event,
        }

    def test_accepts_signed_webhook_over_http(self):
        response = self.client.post(
            "/webhooks/github", content=self.body, headers=self.headers())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["accepted"])

    def test_rejects_bad_signature(self):
        response = self.client.post(
            "/webhooks/github", content=self.body,
            headers=self.headers(signature="sha256=" + "0" * 64))
        self.assertEqual(response.status_code, 403)

    def test_rejects_invalid_event(self):
        response = self.client.post(
            "/webhooks/github", content=self.body,
            headers=self.headers(event="deployment"))
        self.assertEqual(response.status_code, 400)

    def test_deduplicates_repeated_delivery(self):
        first = self.client.post(
            "/webhooks/github", content=self.body, headers=self.headers())
        second = self.client.post(
            "/webhooks/github", content=self.body, headers=self.headers())
        self.assertEqual(first.status_code, 200)
        self.assertTrue(second.json()["duplicate"])


if __name__ == "__main__":
    unittest.main()
