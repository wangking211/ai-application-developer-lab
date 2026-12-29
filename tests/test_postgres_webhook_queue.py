"""PostgreSQL integration tests. Run with LAB_TEST_POSTGRES_DSN set."""
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from lab_app.agent.postgres_state_store import (
    PostgresGitHubWebhookQueue, PostgresStateStore,
)


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class PostgresWebhookQueueIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)

    def setUp(self):
        self.tenant = "pg-test-" + uuid.uuid4().hex
        self.delivery = str(uuid.uuid4())
        self.store.put(
            tenant_id=self.tenant, namespace="github_webhook_events",
            record_id=self.delivery,
            payload={"delivery_id": self.delivery, "status": "queued",
                     "attempts": 0, "event_name": "pull_request"},
            idempotency_key=self.delivery,
        )
        self.queue = PostgresGitHubWebhookQueue(self.store, lease_seconds=10)

    def test_two_workers_cannot_claim_same_event(self):
        def claim(worker):
            return self.queue.claim_next(tenant_id=self.tenant, worker_id=worker)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ["worker-a", "worker-b"]))
        claimed = [event for event in results if event is not None]
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0]["status"], "processing")
        self.assertEqual(claimed[0]["attempts"], 1)

    def test_acknowledge_and_tenant_scoped_metrics(self):
        event = self.queue.claim_next(tenant_id=self.tenant, worker_id="worker-a")
        self.assertIsNotNone(event)
        self.queue.acknowledge(
            tenant_id=self.tenant, delivery_id=self.delivery, worker_id="worker-a")
        metrics = self.store.webhook_queue_metrics(tenant_id=self.tenant)
        self.assertEqual(metrics["processed"], 1)
        self.assertEqual(metrics["queued"], 0)
        self.assertEqual(metrics["processing"], 0)

    def test_retry_uses_backoff_and_attempt_budget(self):
        queue = PostgresGitHubWebhookQueue(
            self.store, max_attempts=1, lease_seconds=10, max_backoff_seconds=30)
        queue.claim_next(tenant_id=self.tenant, worker_id="worker-a")
        event = queue.retry(
            tenant_id=self.tenant, delivery_id=self.delivery,
            worker_id="worker-a", error="temporary")
        self.assertEqual(event["status"], "dead_letter")

    def test_worker_heartbeat_reports_online_then_stopped(self):
        self.store.heartbeat_worker(
            worker_id="worker-heartbeat-test", instance_id="instance-a",
            status="running", metadata={"backend": "postgresql"})
        workers = self.store.list_worker_heartbeats(stale_after_seconds=30)
        match = next(w for w in workers if w["worker_id"] == "worker-heartbeat-test")
        self.assertEqual(match["status"], "running")
        self.store.heartbeat_worker(
            worker_id="worker-heartbeat-test", instance_id="instance-a",
            status="stopped")
        workers = self.store.list_worker_heartbeats(stale_after_seconds=30)
        match = next(w for w in workers if w["worker_id"] == "worker-heartbeat-test")
        self.assertEqual(match["status"], "stopped")

    def test_dead_letter_list_and_audited_replay(self):
        queue = PostgresGitHubWebhookQueue(
            self.store, max_attempts=1, lease_seconds=10)
        queue.claim_next(tenant_id=self.tenant, worker_id="worker-a")
        queue.retry(tenant_id=self.tenant, delivery_id=self.delivery,
                    worker_id="worker-a", error="failed permanently")
        items = self.store.list_dead_letter_events(tenant_id=self.tenant)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["delivery_id"], self.delivery)
        replayed = self.store.replay_dead_letter_event(
            tenant_id=self.tenant, delivery_id=self.delivery,
            approved_by="admin@example.test")
        self.assertEqual(replayed["status"], "queued")
        self.assertEqual(replayed["attempts"], 0)
        self.assertEqual(replayed["replayed_by"], "admin@example.test")
        with self.assertRaises(ValueError):
            self.store.replay_dead_letter_event(
                tenant_id=self.tenant, delivery_id=self.delivery,
                approved_by="admin@example.test")

    def test_state_store_is_tenant_scoped_and_idempotent(self):
        self.assertEqual(
            self.store.get_by_idempotency_key(
                tenant_id=self.tenant, namespace="github_webhook_events",
                idempotency_key=self.delivery)[0],
            self.delivery,
        )
        with self.assertRaises(KeyError):
            self.store.get(
                tenant_id="different-tenant", namespace="github_webhook_events",
                record_id=self.delivery)


if __name__ == "__main__":
    unittest.main()
