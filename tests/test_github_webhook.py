import hashlib
import hmac
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.state_store import SQLiteStateStore


class GitHubWebhookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "state.db")
        self.secret = "test-secret-value-with-at-least-32-characters"
        self.ingress = GitHubWebhookIngress(
            webhook_secret=self.secret, state_store=self.store,
            tenant_resolver=lambda repo: "tenant-a" if repo == "acme/project" else None)
        self.delivery = str(uuid.uuid4())
        self.body = json.dumps({
            "action": "synchronize",
            "repository": {"full_name": "acme/project"},
            "sender": {"login": "developer"},
            "number": 17,
            "pull_request": {"head": {"sha": "a" * 40}},
        }).encode()

    def tearDown(self):
        self.temp.cleanup()

    def signature(self, body=None):
        return "sha256=" + hmac.new(
            self.secret.encode(), body or self.body, hashlib.sha256).hexdigest()

    def accept(self, body=None, delivery=None, event="pull_request", signature=None):
        payload = self.body if body is None else body
        return self.ingress.accept(
            raw_body=payload, signature_header=signature or self.signature(payload),
            delivery_id=delivery or self.delivery, event_name=event)

    def test_accepts_signed_event_and_persists_minimal_envelope(self):
        result = self.accept()
        self.assertTrue(result["accepted"])
        self.assertFalse(result["duplicate"])
        stored = self.store.get(
            tenant_id="tenant-a", namespace="github_webhook_events",
            record_id=self.delivery)
        self.assertEqual(stored["head_sha"], "a" * 40)
        self.assertEqual(stored["status"], "queued")
        self.assertNotIn("pull_request", stored)

    def test_same_delivery_is_deduplicated(self):
        self.accept()
        result = self.accept()
        self.assertTrue(result["duplicate"])

    def test_same_delivery_with_different_payload_is_rejected(self):
        self.accept()
        altered = self.body.replace(b"synchronize", b"opened")
        with self.assertRaises(PermissionError):
            self.accept(body=altered)

    def test_invalid_signature_is_rejected(self):
        with self.assertRaises(PermissionError):
            self.accept(signature="sha256=" + "0" * 64)

    def test_oversized_body_is_rejected_before_parsing(self):
        with self.assertRaises(ValueError):
            self.accept(body=b"x" * (1024 * 1024 + 1))

    def test_unknown_event_type_is_rejected(self):
        with self.assertRaises(ValueError):
            self.accept(event="deployment")

    def test_unmapped_repository_is_rejected(self):
        body = json.dumps({"repository": {"full_name": "other/repo"}}).encode()
        with self.assertRaises(PermissionError):
            self.accept(body=body, delivery=str(uuid.uuid4()))

    def test_invalid_delivery_id_is_rejected(self):
        with self.assertRaises(ValueError):
            self.accept(delivery="not-a-uuid")

    def test_check_run_event_extracts_pr_number_and_head_sha(self):
        body = json.dumps({
            "repository": {"full_name": "acme/project"},
            "check_run": {
                "head_sha": "b" * 40,
                "pull_requests": [{"number": 23}],
            },
            "sender": {"login": "github-actions[bot]"},
        }).encode()
        result = self.accept(
            body=body, delivery=str(uuid.uuid4()), event="check_run")
        stored = self.store.get(
            tenant_id="tenant-a", namespace="github_webhook_events",
            record_id=result["record_id"])
        self.assertEqual(stored["pr_number"], 23)
        self.assertEqual(stored["head_sha"], "b" * 40)

    def test_status_event_extracts_commit_sha_without_pr_number(self):
        body = json.dumps({
            "repository": {"full_name": "acme/project"},
            "sha": "c" * 40, "state": "success",
        }).encode()
        result = self.accept(
            body=body, delivery=str(uuid.uuid4()), event="status")
        stored = self.store.get(
            tenant_id="tenant-a", namespace="github_webhook_events",
            record_id=result["record_id"])
        self.assertIsNone(stored["pr_number"])
        self.assertEqual(stored["head_sha"], "c" * 40)

    def test_invalid_json_is_rejected(self):
        with self.assertRaises(ValueError):
            self.accept(body=b"{broken", delivery=str(uuid.uuid4()))


if __name__ == "__main__":
    unittest.main()
