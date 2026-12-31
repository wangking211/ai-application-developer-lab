import tempfile
import unittest
from pathlib import Path

from lab_app.agent.github_pr_lifecycle import SoftwareRunPRLifecycle
from lab_app.agent.state_store import SQLiteStateStore


SHA = "a" * 40


class FakeReadProvider:
    def __init__(self):
        self.reviews = [{"user": {"login": "reviewer"},
                         "state": "APPROVED",
                         "submitted_at": "2027-01-01T00:00:00Z"}]
        self.protection = {
            "required_pull_request_reviews": {"required_approving_review_count": 1},
            "required_status_checks": {"contexts": ["unit-tests"], "checks": []},
        }
        self.protection_error = None

    def list_reviews(self, repository, pr_number):
        return self.reviews

    def get_branch_protection(self, repository, branch):
        if self.protection_error:
            raise self.protection_error
        return self.protection


class FakeSyncManager:
    def __init__(self):
        self.provider = FakeReadProvider()
        self.snapshot = {
            "state": "open", "draft": False, "merged": False,
            "head_matches_reviewed_manifest": True,
            "unresolved_threads": 0,
            "head_sha": SHA,
            "checks": [{"context": "unit-tests", "state": "success"}],
            "workflow_runs": [],
        }
        self.calls = []

    def sync(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.snapshot)


class FakeDelivery:
    def __init__(self, status="pull_request_open"):
        self.store = None
        self.integration = {
            "publication": {
                "publication_id": "publication-1",
                "provider": "github", "status": status,
                "commit_sha": SHA, "pull_request_number": 9,
                "pull_request_url": "https://github.com/acme/project/pull/9",
                "result_json": {
                    "repository": "acme/project", "base_branch": "main",
                },
            }
        }

    def get_integration(self, *, tenant_id, run_id):
        if tenant_id != "tenant-a":
            raise PermissionError("tenant mismatch")
        return self.integration


class SoftwareRunPRLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "state.db")
        self.delivery = FakeDelivery()
        self.sync = FakeSyncManager()
        self.lifecycle = SoftwareRunPRLifecycle(
            delivery=self.delivery, sync_manager=self.sync, state_store=self.store,
            required_statuses_resolver=lambda **_: [])

    def tearDown(self):
        self.temp.cleanup()

    def test_syncs_against_trusted_persisted_commit_and_evaluates_readiness(self):
        result = self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        self.assertEqual(self.sync.calls[0]["expected_head_sha"], SHA)
        self.assertTrue(result["readiness"]["ready_for_human_approval"])
        self.assertFalse(result["automatic_merge_permitted"])
        stored = self.lifecycle.get(tenant_id="tenant-a", run_id="run-1")
        self.assertEqual(stored["pr_number"], 9)
        self.assertEqual(stored["state"], "ready_for_human_approval")

    def test_unknown_branch_protection_fails_closed(self):
        self.sync.provider.protection_error = PermissionError("provider denied")
        result = self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        self.assertFalse(result["readiness"]["ready_for_human_approval"])
        self.assertEqual(result["protection_error"], "PermissionError")
        self.assertFalse(result["automatic_merge_permitted"])

    def test_head_drift_and_unresolved_review_threads_block_readiness(self):
        self.sync.snapshot["head_matches_reviewed_manifest"] = False
        self.sync.snapshot["unresolved_threads"] = 2
        result = self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        self.assertFalse(result["readiness"]["ready_for_human_approval"])
        self.assertGreaterEqual(len(result["readiness"]["reasons"]), 2)

    def test_changes_requested_blocks_readiness(self):
        self.sync.provider.reviews.append({
            "user": {"login": "reviewer-2"}, "state": "CHANGES_REQUESTED",
            "submitted_at": "2027-01-01T00:01:00Z"})
        result = self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        self.assertFalse(result["readiness"]["ready_for_human_approval"])

    def test_non_published_or_other_provider_run_is_rejected(self):
        self.delivery.integration["publication"]["status"] = "publishing"
        with self.assertRaises(PermissionError):
            self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        self.delivery.integration["publication"]["status"] = "pull_request_open"
        self.delivery.integration["publication"]["provider"] = "gitlab"
        with self.assertRaises(PermissionError):
            self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")

    def test_tenant_scoped_state_isolation(self):
        self.lifecycle.sync_run(tenant_id="tenant-a", run_id="run-1")
        with self.assertRaises(KeyError):
            self.lifecycle.get(tenant_id="tenant-b", run_id="run-1")


if __name__ == "__main__":
    unittest.main()
