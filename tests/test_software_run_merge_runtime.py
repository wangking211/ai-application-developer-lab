import tempfile
import unittest
from pathlib import Path

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    FASTAPI_AVAILABLE = True
except ImportError:
    FastAPI = None
    TestClient = None
    FASTAPI_AVAILABLE = False

from lab_app.agent.state_store import SQLiteStateStore
from lab_app.agent.software_run_merge_runtime import install_software_run_merge_runtime


class FakeDeliveryStore:
    def _connect(self):
        raise AssertionError("runtime wiring must not open a database connection")


class FakeDelivery:
    def __init__(self):
        self.store = FakeDeliveryStore()

    def get_integration(self, *, tenant_id, run_id):
        if tenant_id != "tenant-a":
            raise PermissionError("tenant mismatch")
        return {
            "tenant_id": tenant_id, "run_id": run_id,
            "status": "awaiting_review", "requester_id": "requester-1",
            "review": None, "publication": None,
        }


@unittest.skipUnless(FASTAPI_AVAILABLE, "FastAPI optional dependency is not installed")
class SoftwareRunMergeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = SQLiteStateStore(Path(self.temp.name) / "runtime.db")
        self.app = FastAPI()
        self.delivery = FakeDelivery()
        self.read_tokens = lambda: "read-installation-token"
        self.merge_tokens = lambda: "merge-installation-token"
        self.runtime = install_software_run_merge_runtime(
            self.app, delivery=self.delivery, state_store=self.state,
            read_installation_token_provider=self.read_tokens,
            merge_installation_token_provider=self.merge_tokens,
            admin_authorizer=lambda: {
                "user_id": "tenant-admin", "tenant_id": "tenant-a",
                "tenant_ids": ["tenant-a"], "roles": ["admin"],
            })
        self.client = TestClient(self.app)

    def tearDown(self):
        self.temp.cleanup()

    def test_runtime_builds_separate_read_and_merge_providers(self):
        self.assertIsNot(self.runtime.read_provider, self.runtime.merge_provider)
        self.assertIsNot(self.runtime.read_provider._token_provider,
                         self.runtime.merge_provider._token_provider)
        self.assertIs(self.app.state.software_run_merge_runtime, self.runtime)

    def test_delivery_api_is_mounted_and_uses_host_auth_dependency(self):
        response = self.client.get(
            "/api/admin/software-runs/run-1/delivery?tenant_id=tenant-a")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["requester_id"], "requester-1")

    def test_merge_route_is_mounted_but_requires_distinct_merge_approver(self):
        response = self.client.post(
            "/api/admin/software-runs/run-1/delivery/merge",
            json={"tenant_id": "tenant-a", "confirm_merge": True,
                  "reason": "Human approved the candidate.", "merge_method": "squash"})
        self.assertEqual(response.status_code, 403)
        self.assertIn("merge_approver", response.json()["detail"])

    def test_same_token_provider_callable_is_rejected(self):
        app = FastAPI()
        shared = lambda: "shared-token"
        with self.assertRaises(ValueError):
            install_software_run_merge_runtime(
                app, delivery=self.delivery, state_store=self.state,
                read_installation_token_provider=shared,
                merge_installation_token_provider=shared,
                admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True})


if __name__ == "__main__":
    unittest.main()
