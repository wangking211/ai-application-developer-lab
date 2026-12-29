import hashlib
import hmac
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.github_webhook_queue import GitHubWebhookQueue
from lab_app.agent.state_store import SQLiteStateStore


class WebhookQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "queue.db")
        secret = "a-secure-test-secret-that-is-long-enough"
        self.ingress = GitHubWebhookIngress(
            webhook_secret=secret, state_store=self.store,
            tenant_resolver=lambda repo: "tenant-a")
        self.delivery = str(uuid.uuid4())
        body = json.dumps({"repository": {"full_name": "acme/project"},
                           "action": "opened"}).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        self.ingress.accept(raw_body=body, signature_header=signature,
                            delivery_id=self.delivery, event_name="pull_request")

    def tearDown(self):
        self.temp.cleanup()

    def test_claim_acknowledge_and_idempotent_terminal_state(self):
        queue = GitHubWebhookQueue(self.store)
        event = queue.claim_next(tenant_id="tenant-a", worker_id="worker-1")
        self.assertEqual(event["status"], "processing")
        self.assertEqual(event["attempts"], 1)
        self.assertIsNone(queue.claim_next(tenant_id="tenant-a", worker_id="worker-2"))
        done = queue.acknowledge(
            tenant_id="tenant-a", delivery_id=self.delivery, worker_id="worker-1")
        self.assertEqual(done["status"], "processed")
        self.assertIsNone(queue.claim_next(tenant_id="tenant-a", worker_id="worker-2"))

    def test_worker_ownership_is_enforced(self):
        queue = GitHubWebhookQueue(self.store)
        queue.claim_next(tenant_id="tenant-a", worker_id="worker-1")
        with self.assertRaises(PermissionError):
            queue.acknowledge(
                tenant_id="tenant-a", delivery_id=self.delivery, worker_id="worker-2")

    def test_retry_is_durable_and_backoff_scheduled(self):
        queue = GitHubWebhookQueue(self.store)
        queue.claim_next(tenant_id="tenant-a", worker_id="worker-1")
        retried = queue.retry(
            tenant_id="tenant-a", delivery_id=self.delivery,
            worker_id="worker-1", error="temporary API timeout")
        self.assertEqual(retried["status"], "retry")
        self.assertIsNotNone(retried["available_at"])
        self.assertEqual(retried["last_error"], "temporary API timeout")

    def test_attempt_budget_moves_event_to_dead_letter(self):
        queue = GitHubWebhookQueue(self.store, max_attempts=1)
        queue.claim_next(tenant_id="tenant-a", worker_id="worker-1")
        dead = queue.retry(
            tenant_id="tenant-a", delivery_id=self.delivery,
            worker_id="worker-1", error="permanent failure")
        self.assertEqual(dead["status"], "dead_letter")
        self.assertIsNone(queue.claim_next(tenant_id="tenant-a", worker_id="worker-2"))

    def test_unmapped_tenant_cannot_claim_event(self):
        queue = GitHubWebhookQueue(self.store)
        self.assertIsNone(queue.claim_next(tenant_id="tenant-b", worker_id="worker-b"))


if __name__ == "__main__":
    unittest.main()
