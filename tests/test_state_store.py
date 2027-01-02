import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lab_app.agent.state_store import SQLiteStateStore


class SQLiteStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "state.db"
        self.store = SQLiteStateStore(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def test_persists_across_store_instances(self):
        self.store.put(tenant_id="tenant-a", namespace="handoff",
                       record_id="record-1", payload={"status": "created"})
        restarted = SQLiteStateStore(self.path)
        self.assertEqual(
            restarted.get(tenant_id="tenant-a", namespace="handoff",
                          record_id="record-1"),
            {"status": "created"},
        )

    def test_tenant_isolation_for_get_and_list(self):
        self.store.put(tenant_id="tenant-a", namespace="evidence",
                       record_id="e1", payload={"result": "passed"})
        with self.assertRaises(KeyError):
            self.store.get(tenant_id="tenant-b", namespace="evidence", record_id="e1")
        self.assertEqual(
            self.store.list(tenant_id="tenant-b", namespace="evidence"), []
        )

    def test_idempotency_key_returns_existing_record(self):
        self.store.put(tenant_id="tenant-a", namespace="handoff",
                       record_id="h1", payload={"pr": 12}, idempotency_key="manifest-1")
        self.assertEqual(
            self.store.get_by_idempotency_key(
                tenant_id="tenant-a", namespace="handoff",
                idempotency_key="manifest-1"),
            ("h1", {"pr": 12}),
        )
        with self.assertRaises(ValueError):
            self.store.put(tenant_id="tenant-a", namespace="handoff",
                           record_id="h2", payload={"pr": 13},
                           idempotency_key="manifest-1")

    def test_upsert_updates_payload_without_losing_identity(self):
        self.store.put(tenant_id="tenant-a", namespace="reviews",
                       record_id="r1", payload={"status": "pending"})
        self.store.put(tenant_id="tenant-a", namespace="reviews",
                       record_id="r1", payload={"status": "approved"})
        self.assertEqual(
            self.store.get(tenant_id="tenant-a", namespace="reviews", record_id="r1"),
            {"status": "approved"},
        )

    def test_claim_once_never_overwrites_existing_operation(self):
        claimed, first = self.store.claim_once(
            tenant_id="tenant-a", namespace="merge",
            record_id="operation-1", payload={"status": "pending"},
            idempotency_key="merge-head-a")
        self.assertTrue(claimed)
        self.assertEqual(first["status"], "pending")
        claimed_again, existing = self.store.claim_once(
            tenant_id="tenant-a", namespace="merge",
            record_id="operation-1", payload={"status": "merged"},
            idempotency_key="merge-head-a")
        self.assertFalse(claimed_again)
        self.assertEqual(existing["status"], "pending")
        self.store.put(tenant_id="tenant-a", namespace="merge",
                       record_id="operation-1", payload={"status": "merged"})
        self.assertEqual(self.store.get(
            tenant_id="tenant-a", namespace="merge",
            record_id="operation-1")["status"], "merged")

    def test_concurrent_claim_once_has_exactly_one_winner(self):
        def claim(index):
            return self.store.claim_once(
                tenant_id="tenant-a", namespace="merge",
                record_id="operation-concurrent",
                payload={"winner": index},
                idempotency_key="merge-concurrent")[0]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(claim, range(8)))
        self.assertEqual(sum(bool(x) for x in results), 1)

    def test_fenced_lease_has_single_owner_and_monotonic_token(self):
        first = self.store.acquire_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-a", ttl_seconds=30)
        self.assertIsNotNone(first)
        self.assertEqual(first["fencing_token"], 1)
        self.assertIsNone(self.store.acquire_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-b", ttl_seconds=30))
        self.assertTrue(self.store.release_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-a", fencing_token=first["fencing_token"]))
        second = self.store.acquire_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-b", ttl_seconds=30)
        self.assertIsNotNone(second)
        self.assertEqual(second["fencing_token"], 2)
        self.assertFalse(self.store.release_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-a", fencing_token=first["fencing_token"]))
        self.assertIsNone(self.store.acquire_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-1",
            owner_id="worker-c", ttl_seconds=30))

    def test_concurrent_fenced_lease_has_exactly_one_winner(self):
        def acquire(index):
            return self.store.acquire_lease(
                tenant_id="tenant-a", namespace="release",
                lease_key="candidate-concurrent",
                owner_id=f"worker-{index}", ttl_seconds=30)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(acquire, range(8)))
        self.assertEqual(sum(item is not None for item in results), 1)

    def test_lease_renewal_and_release_require_current_fencing_token(self):
        lease = self.store.acquire_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-2",
            owner_id="worker-a", ttl_seconds=30)
        self.assertTrue(self.store.renew_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-2",
            owner_id="worker-a", fencing_token=lease["fencing_token"],
            ttl_seconds=60))
        self.assertFalse(self.store.renew_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-2",
            owner_id="worker-b", fencing_token=lease["fencing_token"],
            ttl_seconds=60))
        self.assertFalse(self.store.release_lease(
            tenant_id="tenant-a", namespace="release", lease_key="candidate-2",
            owner_id="worker-b", fencing_token=lease["fencing_token"]))

    def test_rejects_invalid_payload_and_oversized_record(self):
        with self.assertRaises(ValueError):
            self.store.put(tenant_id="tenant-a", namespace="x",
                           record_id="1", payload=[])
        with self.assertRaises(ValueError):
            self.store.put(tenant_id="tenant-a", namespace="x",
                           record_id="2", payload={"large": "x" * (2 * 1024 * 1024)})


if __name__ == "__main__":
    unittest.main()
