import hashlib
import hmac
import json
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from lab_app.github_delivery_runtime import install_github_delivery_runtime
    FASTAPI_AVAILABLE = True
except ImportError:
    FastAPI = None
    TestClient = None
    install_github_delivery_runtime = None
    FASTAPI_AVAILABLE = False

from lab_app.agent.state_store import SQLiteStateStore


@unittest.skipUnless(FASTAPI_AVAILABLE, "FastAPI/httpx2 optional dependencies are absent")
class GitHubDeliveryRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "runtime.db")
        self.secret = "runtime-test-webhook-secret-at-least-32-characters"
        self.delivery_id = str(uuid.uuid4())
        self.body = json.dumps({
            "repository": {"full_name": "acme/service"},
            "action": "opened", "number": 41,
        }).encode()
        self.handled = threading.Event()
        self.received = []

    def tearDown(self):
        self.temp.cleanup()

    def test_runtime_mounts_ingress_and_dispatches_event(self):
        def handler(event):
            self.received.append(event["delivery_id"])
            self.handled.set()
            return {"synced": True}

        app = FastAPI()
        runtime = install_github_delivery_runtime(
            app, state_store=self.store, webhook_secret=self.secret,
            tenant_resolver=lambda repo: "tenant-a" if repo == "acme/service" else None,
            tenant_ids_provider=lambda: ["tenant-a"],
            handlers={"pull_request": handler},
            poll_interval_seconds=0.1, worker_id="runtime-test-worker")

        signature = "sha256=" + hmac.new(
            self.secret.encode(), self.body, hashlib.sha256).hexdigest()
        headers = {
            "x-hub-signature-256": signature,
            "x-github-delivery": self.delivery_id,
            "x-github-event": "pull_request",
        }
        with TestClient(app) as client:
            response = client.post("/webhooks/github", content=self.body, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["accepted"])
            self.assertTrue(self.handled.wait(timeout=3))

        event = self.store.get(
            tenant_id="tenant-a", namespace="github_webhook_events",
            record_id=self.delivery_id)
        self.assertEqual(event["status"], "processed")
        self.assertEqual(self.received, [self.delivery_id])
        self.assertIs(app.state.github_delivery_runtime, runtime)
        self.assertIsNone(runtime._task)

    def test_metrics_route_is_mounted_only_with_admin_authorizer(self):
        app = FastAPI()
        install_github_delivery_runtime(
            app, state_store=self.store, webhook_secret=self.secret,
            tenant_resolver=lambda _: "tenant-a",
            tenant_ids_provider=lambda: ["tenant-a"], handlers={},
            admin_authorizer=lambda: {"role": "delivery_admin"})
        with TestClient(app) as client:
            response = client.get("/admin/github-delivery/metrics")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tenants"]["tenant-a"]["queued"], 0)

    def test_dead_letter_and_audit_routes_enforce_tenant_scope(self):
        app = FastAPI()
        install_github_delivery_runtime(
            app, state_store=self.store, webhook_secret=self.secret,
            tenant_resolver=lambda _: "tenant-a",
            tenant_ids_provider=lambda: ["tenant-a"], handlers={},
            admin_authorizer=lambda: {"tenant_ids": ["tenant-a"]})
        with TestClient(app) as client:
            allowed = client.get("/admin/github-delivery/audit/tenant-a")
            denied = client.get("/admin/github-delivery/audit/tenant-b")
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(denied.status_code, 403)

    def test_requires_trusted_tenant_registry_provider(self):
        app = FastAPI()
        with self.assertRaises(ValueError):
            install_github_delivery_runtime(
                app, state_store=self.store, webhook_secret=self.secret,
                tenant_resolver=lambda _: "tenant-a",
                tenant_ids_provider=None, handlers={})


if __name__ == "__main__":
    unittest.main()
