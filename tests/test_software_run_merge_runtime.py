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


class FakeArtifactVerifier:
    def verify(self, **kwargs):
        return {"sha256": kwargs["expected_sha256"], "size_bytes": kwargs.get("expected_size_bytes") or 10}


class FakeSBOMValidator:
    def validate(self, **kwargs):
        return {"valid": True, "package_count": 1}


class FakeReleasePolicy:
    def evaluate(self, **kwargs):
        return {"passed": True, "policy_version": "test-v1", "findings": []}


@unittest.skipUnless(FASTAPI_AVAILABLE, "FastAPI optional dependency is not installed")
class SoftwareRunMergeRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = SQLiteStateStore(Path(self.temp.name) / "runtime.db")
        self.app = FastAPI()
        self.delivery = FakeDelivery()
        self.read_tokens = lambda: "read-installation-token"
        self.merge_tokens = lambda: "merge-installation-token"
        self.release_tokens = lambda: "release-installation-token"
        self.runtime = install_software_run_merge_runtime(
            self.app, delivery=self.delivery, state_store=self.state,
            read_installation_token_provider=self.read_tokens,
            merge_installation_token_provider=self.merge_tokens,
            release_installation_token_provider=self.release_tokens,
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
        self.assertIsNotNone(self.runtime.release_provider)
        self.assertIsNot(self.runtime.release_provider, self.runtime.merge_provider)
        self.assertIsNot(self.runtime.release_provider._token_provider,
                         self.runtime.merge_provider._token_provider)
        self.assertIs(self.app.state.github_app_release_provider,
                      self.runtime.release_provider)
        self.assertIs(self.app.state.software_run_merge_runtime, self.runtime)
        self.assertIs(self.app.state.software_release_service, self.runtime.release_service)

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

    def test_release_candidate_route_is_mounted_and_fails_closed_before_merge(self):
        response = self.client.post(
            "/api/admin/software-runs/run-1/release-candidates",
            json={
                "tenant_id": "tenant-a",
                "version": "1.0.0",
                "channel": "stable",
                "tag_name": "v1.0.0",
                "build_provenance": {
                    "workflow_run_id": 10,
                    "workflow_url": "https://github.com/acme/app/actions/runs/10",
                    "workflow_name": "build",
                    "conclusion": "success",
                    "source_sha": "b" * 40,
                    "recipe_version": "v1",
                },
                "artifacts": [{
                    "name": "app.tar.gz",
                    "uri": "s3://release-bucket/app.tar.gz",
                    "sha256": "c" * 64,
                    "size_bytes": 10,
                    "media_type": "application/gzip",
                }],
                "sbom": {
                    "uri": "s3://release-bucket/sbom.json",
                    "sha256": "d" * 64,
                    "format": "spdx-json",
                },
                "release_notes": "Initial release.",
            })
        self.assertEqual(response.status_code, 403)
        self.assertIn("merged SoftwareRun", response.json()["detail"])

    def test_release_verification_route_requires_trusted_adapters(self):
        response = self.client.post(
            "/api/admin/release-candidates/rc-123/verify",
            json={"tenant_id": "tenant-a"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("adapters", response.json()["detail"])

    def test_governance_adapters_must_be_configured_as_a_complete_set(self):
        app = FastAPI()
        with self.assertRaises(ValueError):
            install_software_run_merge_runtime(
                app, delivery=self.delivery, state_store=self.state,
                read_installation_token_provider=self.read_tokens,
                merge_installation_token_provider=self.merge_tokens,
                admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True},
                artifact_verifier=FakeArtifactVerifier())

    def test_governance_service_is_wired_when_all_adapters_are_injected(self):
        app = FastAPI()
        runtime = install_software_run_merge_runtime(
            app, delivery=self.delivery, state_store=self.state,
            read_installation_token_provider=self.read_tokens,
            merge_installation_token_provider=self.merge_tokens,
            admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True},
            artifact_verifier=FakeArtifactVerifier(),
            sbom_validator=FakeSBOMValidator(),
            release_policy_evaluator=FakeReleasePolicy())
        self.assertIsNotNone(runtime.release_governance_service)
        self.assertIs(app.state.software_release_governance_service,
                      runtime.release_governance_service)

    def test_release_token_provider_must_be_distinct_from_read_and_merge(self):
        app = FastAPI()
        with self.assertRaises(ValueError):
            install_software_run_merge_runtime(
                app, delivery=self.delivery, state_store=self.state,
                read_installation_token_provider=self.read_tokens,
                merge_installation_token_provider=self.merge_tokens,
                release_installation_token_provider=self.merge_tokens,
                admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True})

    def test_release_provider_is_optional_for_existing_runtime_installations(self):
        app = FastAPI()
        runtime = install_software_run_merge_runtime(
            app, delivery=self.delivery, state_store=self.state,
            read_installation_token_provider=self.read_tokens,
            merge_installation_token_provider=self.merge_tokens,
            admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True})
        self.assertIsNone(runtime.release_provider)
        self.assertIsNone(app.state.github_app_release_provider)

    def test_release_publisher_is_wired_only_when_release_app_and_governance_are_configured(self):
        app = FastAPI()
        runtime = install_software_run_merge_runtime(
            app, delivery=self.delivery, state_store=self.state,
            read_installation_token_provider=self.read_tokens,
            merge_installation_token_provider=self.merge_tokens,
            release_installation_token_provider=self.release_tokens,
            admin_authorizer=lambda: {"user_id": "admin", "is_platform_admin": True},
            artifact_verifier=FakeArtifactVerifier(),
            sbom_validator=FakeSBOMValidator(),
            release_policy_evaluator=FakeReleasePolicy())
        self.assertIsNotNone(runtime.release_provider)
        self.assertIsNotNone(runtime.release_governance_service)
        self.assertIsNotNone(runtime.release_publisher)
        self.assertIsNotNone(runtime.release_reconciliation_service)
        self.assertIs(app.state.software_release_publisher,
                      runtime.release_publisher)
        self.assertIs(app.state.software_release_reconciliation_service,
                      runtime.release_reconciliation_service)

    def test_reconciliation_api_fails_closed_without_release_publisher(self):
        response = self.client.post(
            "/api/admin/release-publications/rp-123/reconcile",
            json={"tenant_id": "tenant-a"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("reconciliation is not configured",
                      response.json()["detail"])

    def test_publish_api_fails_closed_without_release_publisher(self):
        response = self.client.post(
            "/api/admin/release-candidates/rc-123/publish",
            json={"tenant_id": "tenant-a", "confirm_publish": True,
                  "reason": "Approved release."})
        self.assertEqual(response.status_code, 503)
        self.assertIn("publisher is not configured", response.json()["detail"])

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
