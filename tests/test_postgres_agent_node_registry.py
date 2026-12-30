"""PostgreSQL integration tests for LAB-005I-01B Agent Node registry."""
import os
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

from lab_app.agent.postgres_state_store import PostgresStateStore
from lab_app.agent.postgres_agent_node_registry import PostgresAgentNodeRegistry


DSN = os.getenv("LAB_TEST_POSTGRES_DSN")


@unittest.skipUnless(DSN, "LAB_TEST_POSTGRES_DSN is not configured")
class PostgresAgentNodeRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStateStore(DSN)
        cls.registry = PostgresAgentNodeRegistry(cls.store)

    def enroll(self, tenant=None, display_name="Build Node"):
        enrollment = self.registry.create_enrollment(
            tenant_id=tenant or ("node-test-" + uuid.uuid4().hex),
            display_name=display_name, created_by="platform-admin",
            ttl_seconds=600, max_concurrency=3)
        return self.registry.consume_enrollment(
            enrollment_code=enrollment["enrollment_code"],
            instance_id="instance-" + uuid.uuid4().hex,
            os_arch="linux-x86_64", metadata={"region": "test"})

    def test_enrollment_code_is_single_use_and_secret_is_not_persisted(self):
        enrollment = self.registry.create_enrollment(
            tenant_id="tenant-" + uuid.uuid4().hex,
            display_name="Node One", created_by="admin", max_concurrency=4)
        registered = self.registry.consume_enrollment(
            enrollment_code=enrollment["enrollment_code"], instance_id="boot-1")
        node = registered["node"]
        self.assertEqual(node["max_concurrency"], 4)
        self.assertNotIn("credential_hash", node)
        self.assertNotIn("node_secret", node)
        self.assertTrue(registered["node_secret"])
        with self.assertRaises(PermissionError):
            self.registry.consume_enrollment(
                enrollment_code=enrollment["enrollment_code"], instance_id="boot-2")

    def test_enrollment_expiry_is_enforced(self):
        enrollment = self.registry.create_enrollment(
            tenant_id="tenant-" + uuid.uuid4().hex,
            display_name="Expired Node", created_by="admin")
        with self.store._connect() as conn:
            conn.execute("""
                UPDATE agent_node_enrollments SET expires_at=now()-interval '1 second'
                WHERE enrollment_id=%s
            """, (enrollment["enrollment_id"],))
        with self.assertRaises(PermissionError):
            self.registry.consume_enrollment(
                enrollment_code=enrollment["enrollment_code"], instance_id="boot-expired")

    def test_node_authentication_heartbeat_and_instance_fencing(self):
        registered = self.enroll()
        node = registered["node"]
        secret = registered["node_secret"]
        with self.assertRaises(PermissionError):
            self.registry.authenticate_node(node_id=node["node_id"], node_secret="wrong")
        active = self.registry.authenticate_node(node_id=node["node_id"], node_secret=secret)
        self.assertEqual(active["tenant_id"], node["tenant_id"])
        for _ in range(2):
            self.assertTrue(self.registry.reserve_slot(node_id=node["node_id"],
                node_secret=secret, instance_id=node["instance_id"]))
        beat = self.registry.heartbeat(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"], current_concurrency=0,
            agent_version="node-agent/1.0", metadata={"load": "normal"})
        self.assertEqual(beat["current_concurrency"], 2)
        rotated = "instance-restart-" + uuid.uuid4().hex
        # A new instance must not zero unresolved server reservations.
        with self.assertRaises(PermissionError):
            self.registry.activate_instance(
                node_id=node["node_id"], node_secret=secret, instance_id=rotated)
        for _ in range(2):
            self.registry.release_slot(node_id=node["node_id"], node_secret=secret,
                                       instance_id=node["instance_id"])
        self.registry.activate_instance(
            node_id=node["node_id"], node_secret=secret, instance_id=rotated)
        with self.assertRaises(PermissionError):
            self.registry.heartbeat(
                node_id=node["node_id"], node_secret=secret,
                instance_id=node["instance_id"], current_concurrency=0)
        current = self.registry.heartbeat(
            node_id=node["node_id"], node_secret=secret,
            instance_id=rotated, current_concurrency=0)
        self.assertEqual(current["instance_id"], rotated)

    def test_concurrency_limit_is_enforced(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        with self.assertRaises(ValueError):
            self.registry.heartbeat(
                node_id=node["node_id"], node_secret=secret,
                instance_id=node["instance_id"], current_concurrency=4)

    def test_concurrency_slots_are_reserved_atomically(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        def reserve(_):
            return self.registry.reserve_slot(
                node_id=node["node_id"], node_secret=secret,
                instance_id=node["instance_id"])
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(reserve, range(8)))
        self.assertEqual(sum(outcomes), node["max_concurrency"])
        self.assertEqual(self.registry.release_slot(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"]), node["max_concurrency"] - 1)

    def test_heartbeat_does_not_overwrite_server_managed_slot_count(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        self.assertTrue(self.registry.reserve_slot(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"]))
        self.registry.heartbeat(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"], current_concurrency=None)
        current = next(item for item in self.registry.list_nodes(
            tenant_id=node["tenant_id"]) if item["node_id"] == node["node_id"])
        self.assertEqual(current["current_concurrency"], 1)

    def test_maintenance_generation_persists_and_blocks_atomic_reservations(self):
        registration = self.enroll()
        n, secret = registration["node"], registration["node_secret"]
        args = dict(node_id=n["node_id"], node_secret=secret, instance_id=n["instance_id"])
        scoped = dict(tenant_id=n["tenant_id"], node_id=n["node_id"], instance_id=n["instance_id"])
        self.assertTrue(self.registry.reserve_slot(**args))
        gate = self.registry.begin_maintenance(**scoped, requested_by="admin")
        self.assertEqual(gate["reserved_slots"], 1)
        self.assertEqual(self.registry.begin_maintenance(**scoped, requested_by="admin")["maintenance_id"],
                         gate["maintenance_id"])
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertFalse(any(pool.map(lambda _: self.registry.reserve_slot(**args), range(8))))
        with self.assertRaises(PermissionError):
            self.registry.activate_instance(**args)
        self.registry.heartbeat(**args, current_concurrency=0)
        self.assertEqual(self.registry.node_maintenance_status(**args)["reserved_slots"], 1)
        with self.assertRaises(ValueError):
            self.registry.end_maintenance(**scoped, maintenance_id=gate["maintenance_id"], resumed_by="admin")
        self.registry.release_slot(**args)
        n2 = self.registry.activate_instance(**args)
        self.assertEqual(n2["maintenance_id"], gate["maintenance_id"])
        self.assertFalse(self.registry.reserve_slot(**args))
        with self.assertRaises(ValueError):
            self.registry.end_maintenance(**scoped, maintenance_id="f" * 32, resumed_by="admin")
        self.registry.end_maintenance(**scoped, maintenance_id=gate["maintenance_id"], resumed_by="admin")
        self.assertTrue(self.registry.reserve_slot(**args))
        self.registry.release_slot(**args)
        newer = self.registry.begin_maintenance(**scoped, requested_by="admin")
        self.assertNotEqual(newer["maintenance_id"], gate["maintenance_id"])
        with self.assertRaises(ValueError):
            self.registry.end_maintenance(**scoped, maintenance_id=gate["maintenance_id"], resumed_by="admin")

    def test_maintenance_cannot_cross_scope_or_rotate_instance(self):
        r = self.enroll()
        n, secret = r["node"], r["node_secret"]
        scoped = dict(tenant_id=n["tenant_id"], node_id=n["node_id"], instance_id=n["instance_id"])
        with self.assertRaises(KeyError):
            self.registry.begin_maintenance(**{**scoped, "tenant_id": "wrong"}, requested_by="admin")
        self.registry.begin_maintenance(**scoped, requested_by="admin")
        with self.assertRaises(PermissionError):
            self.registry.activate_instance(node_id=n["node_id"], node_secret=secret,
                                             instance_id="other-instance")
        self.assertTrue(self.registry.maintenance_status(**scoped)["maintenance_active"])

    def test_runtime_report_is_untrusted_until_admin_approval(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        reported = self.registry.report_runtime(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"], runtime_id="codex",
            version="1.2.3", capabilities=["coding", "python", "shell"])
        self.assertFalse(reported["approved"])
        self.assertEqual(self.registry.list_approved_runtimes(
            tenant_id=node["tenant_id"]), [])
        approved = self.registry.approve_runtime(
            tenant_id=node["tenant_id"], node_id=node["node_id"],
            runtime_id="codex", approved_capabilities=["coding", "python"],
            approved_by="platform-admin")
        self.assertTrue(approved["approved"])
        self.assertEqual(approved["approved_capabilities"], ["coding", "python"])
        self.assertEqual(len(self.registry.list_approved_runtimes(
            tenant_id=node["tenant_id"])), 1)
        with self.assertRaises(ValueError):
            self.registry.approve_runtime(
                tenant_id=node["tenant_id"], node_id=node["node_id"],
                runtime_id="codex", approved_capabilities=["unknown-capability"],
                approved_by="platform-admin")

    def test_runtime_version_change_invalidates_previous_approval(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        args = dict(node_id=node["node_id"], node_secret=secret,
                    instance_id=node["instance_id"], runtime_id="opencode",
                    capabilities=["coding", "python"])
        self.registry.report_runtime(version="1.0.0", **args)
        self.registry.approve_runtime(
            tenant_id=node["tenant_id"], node_id=node["node_id"],
            runtime_id="opencode", approved_capabilities=["coding"],
            approved_by="admin")
        changed = self.registry.report_runtime(version="2.0.0", **args)
        self.assertFalse(changed["approved"])
        self.assertEqual(self.registry.list_approved_runtimes(
            tenant_id=node["tenant_id"]), [])

    def test_node_revocation_invalidates_credentials_and_runtime_approval(self):
        registered = self.enroll()
        node, secret = registered["node"], registered["node_secret"]
        self.registry.report_runtime(
            node_id=node["node_id"], node_secret=secret,
            instance_id=node["instance_id"], runtime_id="codex",
            version="1.0", capabilities=["coding"])
        self.registry.approve_runtime(
            tenant_id=node["tenant_id"], node_id=node["node_id"],
            runtime_id="codex", approved_capabilities=["coding"],
            approved_by="admin")
        revoked = self.registry.revoke_node(
            tenant_id=node["tenant_id"], node_id=node["node_id"],
            revoked_by="admin", reason="Node decommissioned by operator")
        self.assertEqual(revoked["status"], "disabled")
        with self.assertRaises(PermissionError):
            self.registry.authenticate_node(node_id=node["node_id"], node_secret=secret)
        self.assertEqual(self.registry.list_approved_runtimes(
            tenant_id=node["tenant_id"]), [])

    def test_node_listing_is_tenant_scoped(self):
        registered = self.enroll()
        node = registered["node"]
        self.assertEqual(len(self.registry.list_nodes(tenant_id=node["tenant_id"])), 1)
        self.assertEqual(self.registry.list_nodes(tenant_id="unrelated-tenant"), [])


if __name__ == "__main__":
    unittest.main()

