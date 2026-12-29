import hashlib
import hmac
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from lab_app.agent.github_webhook import GitHubWebhookIngress
from lab_app.agent.github_webhook_dispatcher import GitHubWebhookDispatcher
from lab_app.agent.github_webhook_queue import GitHubWebhookQueue
from lab_app.agent.state_store import SQLiteStateStore


class WebhookDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "dispatcher.db")
        self.delivery = str(uuid.uuid4())
        secret = "dispatcher-test-secret-long-enough-for-hmac"
        body = json.dumps({"repository": {"full_name": "acme/project"},
                           "action": "opened", "number": 8}).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        GitHubWebhookIngress(
            webhook_secret=secret, state_store=self.store,
            tenant_resolver=lambda _: "tenant-a").accept(
                raw_body=body, signature_header=signature,
                delivery_id=self.delivery, event_name="pull_request")
        self.queue = GitHubWebhookQueue(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def test_dispatches_to_injected_handler_and_acknowledges(self):
        received = []
        dispatcher = GitHubWebhookDispatcher(
            self.queue, {"pull_request": lambda event: received.append(event["pr_number"]) or {"synced": True}})
        result = dispatcher.process_one(tenant_id="tenant-a", worker_id="worker-a")
        self.assertEqual(result["status"], "processed")
        self.assertEqual(received, [8])

    def test_handler_failure_schedules_retry_without_losing_event(self):
        dispatcher = GitHubWebhookDispatcher(
            self.queue, {"pull_request": lambda event: (_ for _ in ()).throw(RuntimeError("temporary"))})
        result = dispatcher.process_one(tenant_id="tenant-a", worker_id="worker-a")
        self.assertEqual(result["status"], "retry")
        event = self.store.get(
            tenant_id="tenant-a", namespace="github_webhook_events",
            record_id=self.delivery)
        self.assertEqual(event["last_error"], "RuntimeError: temporary")

    def test_unregistered_event_is_not_silently_acknowledged(self):
        dispatcher = GitHubWebhookDispatcher(self.queue, {})
        result = dispatcher.process_one(tenant_id="tenant-a", worker_id="worker-a")
        self.assertEqual(result["status"], "retry")

    def test_rejects_non_callable_handlers(self):
        with self.assertRaises(ValueError):
            GitHubWebhookDispatcher(self.queue, {"pull_request": "not-a-handler"})


if __name__ == "__main__":
    unittest.main()
