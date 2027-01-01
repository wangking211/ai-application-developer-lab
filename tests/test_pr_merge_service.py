import tempfile
import unittest
from pathlib import Path

from lab_app.agent.github_pr_merge import SoftwareRunPRMergeService
from lab_app.agent.state_store import SQLiteStateStore


HEAD = "a" * 40
MERGE_SHA = "b" * 40


class FakeReadProvider:
    def __init__(self):
        self.pr = {
            "state": "open", "merged": False, "draft": False,
            "mergeable": True,
            "head": {"sha": HEAD, "ref": "feature/run-1",
                     "repo": {"full_name": "acme/project"}},
            "base": {"ref": "main",
                     "repo": {"full_name": "acme/project"}},
        }

    def fetch_pr(self, repository, pr_number):
        return dict(self.pr)


class FakeLifecycle:
    def __init__(self, provider):
        self.sync_manager = type("SyncManager", (), {"provider": provider})()
        self.snapshot = {
            "head_sha": HEAD, "head_branch": "feature/run-1",
            "base_branch": "main",
            "head_matches_reviewed_manifest": True,
        }
        self.readiness = {"ready_for_human_approval": True, "reasons": []}
        self.calls = []

    def sync_run(self, *, tenant_id, run_id):
        self.calls.append((tenant_id, run_id))
        return {
            "repository": "acme/project", "pr_number": 9,
            "observed_head_sha": self.snapshot["head_sha"],
            "snapshot": dict(self.snapshot),
            "readiness": dict(self.readiness),
        }


class FakeMergeProvider:
    def __init__(self):
        self.calls = []
        self.result = {"merged": True, "merge_commit_sha": MERGE_SHA,
                       "merge_method": "squash"}
        self.error = None

    def merge_pull_request(self, repository, pr_number, *,
                           expected_head_sha, merge_method):
        self.calls.append((repository, pr_number, expected_head_sha, merge_method))
        if self.error:
            raise self.error
        return dict(self.result)


class FakeDelivery:
    def __init__(self):
        self.store = None
        self.integration = {
            "status": "pull_request_open",
            "requester_id": "requester-1",
            "review": {"reviewer_id": "code-reviewer", "decision": "approved"},
            "publication": {
                "provider": "github", "status": "pull_request_open",
                "branch_name": "feature/run-1",
                "commit_sha": HEAD, "pull_request_number": 9,
                "result_json": {"repository": "acme/project", "base_branch": "main"},
            },
        }

    def get_integration(self, *, tenant_id, run_id):
        if tenant_id != "tenant-a":
            raise PermissionError("tenant mismatch")
        return self.integration


class PRMergeServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "merge.db")
        self.delivery = FakeDelivery()
        self.read = FakeReadProvider()
        self.lifecycle = FakeLifecycle(self.read)
        self.writer = FakeMergeProvider()
        self.service = SoftwareRunPRMergeService(
            delivery=self.delivery, pr_lifecycle=self.lifecycle,
            state_store=self.store, merge_provider=self.writer,
            read_provider=self.read)
        self.finalized = []
        self.service._mark_database_merged = lambda **kwargs: self.finalized.append(kwargs)

    def tearDown(self):
        self.temp.cleanup()

    def approver(self):
        return {"user_id": "merge-approver", "tenant_id": "tenant-a",
                "tenant_ids": ["tenant-a"], "roles": ["merge_approver"]}

    def approve(self):
        return self.service.approve_and_merge(
            tenant_id="tenant-a", run_id="run-1", reviewer=self.approver(),
            confirm_merge=True, reason="Release candidate accepted.")

    def test_merge_requires_independent_reviewer_and_explicit_approval(self):
        with self.assertRaises(ValueError):
            self.service.approve_and_merge(
                tenant_id="tenant-a", run_id="run-1", reviewer=self.approver(),
                confirm_merge=False, reason="Approved.")
        reviewer = {"user_id": "code-reviewer", "tenant_id": "tenant-a",
                    "roles": ["merge_approver"]}
        with self.assertRaises(PermissionError):
            self.service.approve_and_merge(
                tenant_id="tenant-a", run_id="run-1", reviewer=reviewer,
                confirm_merge=True, reason="Approved.")
        self.assertEqual(self.writer.calls, [])

    def test_merge_uses_fresh_sha_and_records_merge_receipt(self):
        result = self.approve()
        self.assertEqual(result["status"], "merged")
        self.assertEqual(result["merge_commit_sha"], MERGE_SHA)
        self.assertEqual(self.writer.calls, [
            ("acme/project", 9, HEAD, "squash")])
        self.assertEqual(self.finalized[0]["head_sha"], HEAD)
        self.assertEqual(self.finalized[0]["merge_sha"], MERGE_SHA)

    def test_blocked_readiness_never_calls_merge_provider(self):
        self.lifecycle.readiness = {
            "ready_for_human_approval": False,
            "reasons": ["Required check failed"],
        }
        with self.assertRaises(PermissionError):
            self.approve()
        self.assertEqual(self.writer.calls, [])

    def test_head_drift_after_sync_blocks_merge(self):
        self.read.pr["head"]["sha"] = "c" * 40
        with self.assertRaises(PermissionError):
            self.approve()
        self.assertEqual(self.writer.calls, [])

    def test_unmergeable_or_draft_pr_blocks_merge(self):
        self.read.pr["mergeable"] = False
        with self.assertRaises(PermissionError):
            self.approve()
        self.assertEqual(self.writer.calls, [])

    def test_duplicate_approval_does_not_repeat_merge(self):
        first = self.approve()
        second = self.approve()
        self.assertEqual(first["merge_id"], second["merge_id"])
        self.assertEqual(len(self.writer.calls), 1)

    def test_ambiguous_merge_requires_reconciliation_before_retry(self):
        self.writer.error = TimeoutError("network timeout")
        with self.assertRaises(RuntimeError):
            self.approve()
        self.assertEqual(len(self.writer.calls), 1)
        operation = self.store.list(
            tenant_id="tenant-a", namespace="software_run_pr_merge_operations")[0]["payload"]
        self.assertEqual(operation["status"], "needs_reconciliation")
        with self.assertRaises(RuntimeError):
            self.approve()
        self.assertEqual(len(self.writer.calls), 1)

    def test_reconcile_confirms_remote_merge_without_second_merge_call(self):
        self.writer.error = TimeoutError("network timeout")
        with self.assertRaises(RuntimeError):
            self.approve()
        operation = self.store.list(
            tenant_id="tenant-a", namespace="software_run_pr_merge_operations")[0]["payload"]
        self.read.pr.update(
            state="closed", merged=True, merge_commit_sha=MERGE_SHA)
        result = self.service.reconcile(
            tenant_id="tenant-a", run_id="run-1",
            merge_id=operation["merge_id"], reviewer=self.approver())
        self.assertEqual(result["status"], "merged")
        self.assertEqual(len(self.writer.calls), 1)
        self.assertEqual(len(self.finalized), 1)

    def test_reconcile_non_merged_pr_requires_new_explicit_approval(self):
        self.writer.error = TimeoutError("network timeout")
        with self.assertRaises(RuntimeError):
            self.approve()
        operation = self.store.list(
            tenant_id="tenant-a", namespace="software_run_pr_merge_operations")[0]["payload"]
        result = self.service.reconcile(
            tenant_id="tenant-a", run_id="run-1",
            merge_id=operation["merge_id"], reviewer=self.approver())
        self.assertEqual(result["status"], "not_merged_requires_new_approval")
        self.writer.error = None
        self.approve()
        self.assertEqual(len(self.writer.calls), 2)

    def test_wrong_tenant_and_role_are_rejected(self):
        with self.assertRaises(PermissionError):
            self.service.approve_and_merge(
                tenant_id="tenant-a", run_id="run-1",
                reviewer={"user_id": "viewer", "tenant_id": "tenant-a",
                          "roles": ["viewer"]},
                confirm_merge=True, reason="Approved.")
        with self.assertRaises(PermissionError):
            self.service.approve_and_merge(
                tenant_id="tenant-b", run_id="run-1",
                reviewer=self.approver(), confirm_merge=True, reason="Approved.")

    def test_requester_cannot_approve_merge(self):
        self.delivery.integration["requester_id"] = "merge-approver"
        with self.assertRaises(PermissionError):
            self.approve()
        self.assertEqual(self.writer.calls, [])


if __name__ == "__main__":
    unittest.main()
