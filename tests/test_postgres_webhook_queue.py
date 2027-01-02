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
            approved_by="admin@example.test", reason="Verified handler dependency recovered")
        self.assertEqual(replayed["status"], "queued")
        self.assertEqual(replayed["attempts"], 0)
        self.assertEqual(replayed["replayed_by"], "admin@example.test")
        self.assertEqual(replayed["replay_reason"], "Verified handler dependency recovered")
        audit = self.store.list_delivery_audit(tenant_id=self.tenant)
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["action"], "dead_letter_replay")
        self.assertEqual(audit[0]["actor_id"], "admin@example.test")
        self.assertEqual(audit[0]["reason"], "Verified handler dependency recovered")
        self.assertEqual(audit[0]["details"]["previous_attempts"], 1)
        with self.assertRaises(ValueError):
            self.store.replay_dead_letter_event(
                tenant_id=self.tenant, delivery_id=self.delivery,
                approved_by="admin@example.test", reason="Second replay should be rejected")

    def test_worker_lease_renewal_extends_only_owned_processing_events(self):
        worker_id = "lease-test-" + uuid.uuid4().hex
        event = self.queue.claim_next(tenant_id=self.tenant, worker_id=worker_id)
        before = event["lease_until"]
        renewed = self.store.renew_worker_leases(
            worker_id=worker_id, lease_seconds=120)
        self.assertEqual(renewed, 1)
        current = self.store.get(
            tenant_id=self.tenant, namespace="github_webhook_events",
            record_id=self.delivery)
        self.assertGreater(current["lease_until"], before)
        self.assertEqual(self.store.renew_worker_leases(
            worker_id="other-worker-" + uuid.uuid4().hex, lease_seconds=120), 0)

    def test_prometheus_metrics_include_queue_and_worker_states(self):
        self.store.heartbeat_worker(
            worker_id="metrics-worker", instance_id="metrics-instance",
            status="running")
        exposition = self.store.prometheus_metrics()
        self.assertIn('github_delivery_workers{state="running"}', exposition)
        self.assertIn('github_delivery_queue_events{tenant_id="', exposition)
        self.assertTrue(exposition.endswith("\n"))

    def test_processed_event_retention_cleanup_is_bounded(self):
        self.queue.claim_next(tenant_id=self.tenant, worker_id="worker-a")
        self.queue.acknowledge(
            tenant_id=self.tenant, delivery_id=self.delivery, worker_id="worker-a")
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE state_records SET updated_at=now() - interval '10 days'
                WHERE tenant_id=%s AND namespace='github_webhook_events' AND record_id=%s
            """, (self.tenant, self.delivery))
        removed = self.store.cleanup_processed_events(older_than_days=7, limit=1)
        self.assertEqual(removed, 1)
        with self.assertRaises(KeyError):
            self.store.get(
                tenant_id=self.tenant, namespace="github_webhook_events",
                record_id=self.delivery)

    def test_fenced_publication_lease_has_one_concurrent_winner(self):
        lease_key = "candidate-" + uuid.uuid4().hex
        def acquire(owner):
            return self.store.acquire_lease(
                tenant_id=self.tenant, namespace="release-publication",
                lease_key=lease_key, owner_id=owner, ttl_seconds=30)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(acquire, [f"worker-{i}" for i in range(8)]))
        winners = [item for item in results if item is not None]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        self.assertTrue(self.store.release_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id=winner["owner_id"],
            fencing_token=winner["fencing_token"]))
        successor = self.store.acquire_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="successor", ttl_seconds=30)
        self.assertIsNotNone(successor)
        self.assertEqual(successor["fencing_token"], winner["fencing_token"] + 1)
        self.assertFalse(self.store.release_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id=winner["owner_id"],
            fencing_token=winner["fencing_token"]))

    def test_fenced_lease_serializes_separate_state_store_instances(self):
        other_store = PostgresStateStore(DSN)
        lease_key = "multi-runtime-" + uuid.uuid4().hex
        def acquire(item):
            store, owner = item
            return store.acquire_lease(
                tenant_id=self.tenant, namespace="release-publication",
                lease_key=lease_key, owner_id=owner, ttl_seconds=30)
        workers = [
            (self.store if index % 2 == 0 else other_store, f"runtime-{index}")
            for index in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(acquire, workers))
        self.assertEqual(sum(item is not None for item in results), 1)

    def test_expired_lease_can_be_taken_over_after_worker_crash(self):
        lease_key = "crash-recovery-" + uuid.uuid4().hex
        first = self.store.acquire_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="crashed-worker", ttl_seconds=30)
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE distributed_leases
                SET expires_at=clock_timestamp() - interval '1 second'
                WHERE tenant_id=%s AND namespace=%s AND lease_key=%s
            """, (self.tenant, "release-publication", lease_key))
        successor = self.store.acquire_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="recovery-worker", ttl_seconds=30)
        self.assertEqual(successor["fencing_token"], first["fencing_token"] + 1)
        self.assertFalse(self.store.release_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="crashed-worker",
            fencing_token=first["fencing_token"]))

    def test_fenced_publication_lease_renewal_is_owner_scoped(self):
        lease_key = "candidate-" + uuid.uuid4().hex
        lease = self.store.acquire_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="owner-a", ttl_seconds=30)
        self.assertIsNotNone(lease)
        self.assertTrue(self.store.renew_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="owner-a",
            fencing_token=lease["fencing_token"], ttl_seconds=60))
        self.assertFalse(self.store.renew_lease(
            tenant_id=self.tenant, namespace="release-publication",
            lease_key=lease_key, owner_id="owner-b",
            fencing_token=lease["fencing_token"], ttl_seconds=60))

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
