import tempfile
import unittest
from pathlib import Path

from lab_app.agent.github_sync import GitHubPullRequestSyncManager
from lab_app.agent.state_store import SQLiteStateStore


class FakeReadProvider:
    def __init__(self):
        self.pr = {
            "html_url": "https://github.com/acme/project/pull/7",
            "state": "open", "draft": True, "merged": False,
            "base": {"ref": "main", "sha": "b" * 40},
            "head": {"ref": "lab/task", "sha": "a" * 40},
        }
        self.reviews = []
        self.threads = []
        self.checks = []
        self.runs = []

    def fetch_pr(self, repository, pr_number):
        return self.pr

    def list_reviews(self, repository, pr_number):
        return self.reviews

    def list_review_threads(self, repository, pr_number):
        return self.threads

    def get_commit_status(self, repository, commit_sha):
        return self.checks

    def list_workflow_runs(self, repository, commit_sha):
        return self.runs


class GitHubSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "state.db")
        self.provider = FakeReadProvider()
        self.manager = GitHubPullRequestSyncManager(self.provider, self.store)

    def tearDown(self):
        self.temp.cleanup()

    def sync(self, expected="a" * 40):
        return self.manager.sync(
            tenant_id="tenant-a", repository="acme/project",
            pr_number=7, expected_head_sha=expected)

    def test_syncs_pr_and_persists_review_threads_and_ci(self):
        self.provider.reviews = [
            {"user": {"login": "reviewer-a"}, "state": "APPROVED",
             "submitted_at": "2026-12-29T10:00:00Z"}
        ]
        self.provider.threads = [{"isResolved": True}, {"isResolved": False}]
        self.provider.checks = [{"context": "unit-tests", "state": "success"}]
        self.provider.runs = [{"name": "CI", "status": "completed",
                               "conclusion": "success"}]
        result = self.sync()
        self.assertTrue(result["head_matches_reviewed_manifest"])
        self.assertEqual(result["review_state"], "approved")
        self.assertEqual(result["unresolved_threads"], 1)
        self.assertEqual(result["check_state"], "passed")
        restarted_store = SQLiteStateStore(Path(self.temp.name) / "state.db")
        restarted = GitHubPullRequestSyncManager(self.provider, restarted_store)
        stored = restarted.get_snapshot(
            tenant_id="tenant-a", repository="acme/project", pr_number=7)
        self.assertEqual(stored["head_sha"], "a" * 40)

    def test_detects_head_moved_since_reviewed_manifest(self):
        result = self.sync(expected="c" * 40)
        self.assertFalse(result["head_matches_reviewed_manifest"])

    def test_changes_requested_overrides_other_review_states(self):
        self.provider.reviews = [
            {"user": {"login": "reviewer-a"}, "state": "APPROVED",
             "submitted_at": "2026-12-29T10:00:00Z"},
            {"user": {"login": "reviewer-b"}, "state": "CHANGES_REQUESTED",
             "submitted_at": "2026-12-29T11:00:00Z"},
        ]
        self.assertEqual(self.sync()["review_state"], "changes_requested")

    def test_latest_review_by_same_reviewer_wins(self):
        self.provider.reviews = [
            {"user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED",
             "submitted_at": "2026-12-29T10:00:00Z"},
            {"user": {"login": "reviewer-a"}, "state": "APPROVED",
             "submitted_at": "2026-12-29T11:00:00Z"},
        ]
        self.assertEqual(self.sync()["review_state"], "approved")

    def test_failed_check_overrides_pending(self):
        self.provider.checks = [
            {"state": "pending"}, {"state": "failure"}
        ]
        self.assertEqual(self.sync()["check_state"], "failed")

    def test_pending_checks_are_not_treated_as_passed(self):
        self.provider.runs = [{"status": "in_progress"}]
        self.assertEqual(self.sync()["check_state"], "pending")

    def test_rejects_missing_head_sha(self):
        self.provider.pr["head"]["sha"] = ""
        with self.assertRaises(RuntimeError):
            self.sync()

    def test_tenant_isolation(self):
        self.sync()
        with self.assertRaises(PermissionError):
            self.manager.get_snapshot(
                tenant_id="tenant-b", repository="acme/project", pr_number=7)


if __name__ == "__main__":
    unittest.main()
