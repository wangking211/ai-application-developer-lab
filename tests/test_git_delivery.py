import subprocess
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.git_delivery import GitDeliveryManager
from lab_app.agent.quality import QualityManager, QualityThresholds
from lab_app.agent.workspace import WorkspaceManager


PASS_XML = """<testsuites><testsuite><testcase classname="unit" name="ok"/></testsuite></testsuites>"""
FAIL_XML = """<testsuites><testsuite><testcase classname="unit" name="bad"><failure message="assertion">failed</failure></testcase></testsuite></testsuites>"""


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False,
    ).stdout.strip()


class GitDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "LAB Test")
        git(self.repo, "config", "user.email", "lab@example.invalid")
        (self.repo / "README.md").write_text("initial\n", encoding="utf-8")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        git(self.repo, "add", "README.md", "src/app.py")
        git(self.repo, "commit", "-m", "initial")
        self.workspaces = WorkspaceManager(self.root / "workspaces")
        self.workspaces.register_repository(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
        )
        self.workspace = self.workspaces.create_worktree(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", task_id="delivery-task",
        )
        self.quality = QualityManager()
        self.delivery = GitDeliveryManager(self.workspaces, self.quality)

    def tearDown(self):
        self.temp.cleanup()

    def passed_evidence(self):
        return self.quality.ingest(
            tenant_id="tenant-a", workspace_id=self.workspace["workspace_id"],
            test_run_id="run-pass", junit_xml=PASS_XML,
            thresholds=QualityThresholds(min_pass_rate=1.0),
        )

    def test_manifest_captures_diff_hash_branch_and_untracked_hash(self):
        worktree = Path(self.workspace["worktree_path"])
        (worktree / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        (worktree / "notes.md").write_text("new note\n", encoding="utf-8")
        result = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        self.assertEqual(result["branch"], self.workspace["branch"])
        self.assertEqual(result["base_commit"], self.workspace["base_commit"])
        self.assertEqual(len(result["diff_sha256"]), 64)
        self.assertEqual(len(result["change_set_sha256"]), 64)
        self.assertNotEqual(result["diff_sha256"], result["change_set_sha256"])
        self.assertTrue(result["changed_files"])
        self.assertEqual(result["untracked_files"][0]["path"], "notes.md")
        self.assertEqual(result["status"], "draft")

    def test_manifest_rejects_sensitive_untracked_files(self):
        worktree = Path(self.workspace["worktree_path"])
        (worktree / ".env").write_text("TOKEN=not-real", encoding="utf-8")
        with self.assertRaises(PermissionError):
            self.delivery.create_manifest(
                workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")

    def test_cross_tenant_cannot_create_or_read_manifest(self):
        with self.assertRaises(PermissionError):
            self.delivery.create_manifest(
                workspace_id=self.workspace["workspace_id"], tenant_id="tenant-b")
        manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        with self.assertRaises(PermissionError):
            self.delivery.get_manifest(manifest["manifest_id"], "tenant-b")

    def test_quality_gate_must_pass_before_review_submission(self):
        failed = self.quality.ingest(
            tenant_id="tenant-a", workspace_id=self.workspace["workspace_id"],
            test_run_id="run-fail", junit_xml=FAIL_XML)
        manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        with self.assertRaises(PermissionError):
            self.delivery.submit_for_review(
                manifest_id=manifest["manifest_id"], tenant_id="tenant-a",
                author_id="author-a", quality_evidence_id=failed["evidence_id"])

    def test_author_cannot_approve_own_change_and_reviewer_can_approve(self):
        evidence = self.passed_evidence()
        manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a",
            quality_evidence_id=evidence["evidence_id"])
        review = self.delivery.submit_for_review(
            manifest_id=manifest["manifest_id"], tenant_id="tenant-a",
            author_id="author-a", quality_evidence_id=evidence["evidence_id"])
        with self.assertRaises(PermissionError):
            self.delivery.decide_review(
                review_id=review["review_id"], tenant_id="tenant-a",
                reviewer_id="author-a", approved=True)
        approved = self.delivery.decide_review(
            review_id=review["review_id"], tenant_id="tenant-a",
            reviewer_id="reviewer-b", approved=True, comment="Reviewed.")
        self.assertEqual(approved["status"], "approved_for_merge")
        self.assertEqual(approved["reviewer_id"], "reviewer-b")

    def test_review_rejection_requests_changes_and_cannot_be_replayed(self):
        evidence = self.passed_evidence()
        manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        review = self.delivery.submit_for_review(
            manifest_id=manifest["manifest_id"], tenant_id="tenant-a",
            author_id="author-a", quality_evidence_id=evidence["evidence_id"])
        rejected = self.delivery.decide_review(
            review_id=review["review_id"], tenant_id="tenant-a",
            reviewer_id="reviewer-b", approved=False, comment="Please fix.")
        self.assertEqual(rejected["status"], "changes_requested")
        with self.assertRaises(ValueError):
            self.delivery.decide_review(
                review_id=review["review_id"], tenant_id="tenant-a",
                reviewer_id="reviewer-c", approved=True)

    def test_manifest_does_not_commit_or_push(self):
        worktree = Path(self.workspace["worktree_path"])
        (worktree / "README.md").write_text("changed\n", encoding="utf-8")
        before = git(worktree, "rev-parse", "HEAD")
        self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        after = git(worktree, "rev-parse", "HEAD")
        self.assertEqual(before, after)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.workspace["base_commit"])


if __name__ == "__main__":
    unittest.main()
