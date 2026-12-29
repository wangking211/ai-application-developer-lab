import subprocess
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.github_handoff import GitHubHandoffManager
from lab_app.agent.git_delivery import GitDeliveryManager
from lab_app.agent.quality import QualityManager
from lab_app.agent.workspace import WorkspaceManager


PASS_XML = """<testsuites><testsuite><testcase classname="unit" name="ok"/></testsuite></testsuites>"""


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False,
    ).stdout.strip()


class FakeProvider:
    def __init__(self, head_sha, base_sha):
        self.refs = {"lab/task-branch": head_sha, "main": base_sha}
        self.comparison = {"status": "ahead", "ahead_by": 1, "behind_by": 0,
                           "too_large": False}
        self.created = []

    def resolve_ref(self, repository, ref):
        if ref not in self.refs:
            raise FileNotFoundError(ref)
        return self.refs[ref]

    def compare(self, repository, base, head):
        return dict(self.comparison)

    def create_pull_request(self, **kwargs):
        self.created.append(kwargs)
        return {"number": 42, "url": "https://github.com/example/repo/pull/42"}


class GitHubHandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "LAB Test")
        git(self.repo, "config", "user.email", "lab@example.invalid")
        (self.repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-m", "initial")
        self.workspaces = WorkspaceManager(self.root / "workspaces")
        self.workspaces.register_repository(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
        )
        self.workspace = self.workspaces.create_worktree(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", task_id="task",
        )
        self.quality = QualityManager()
        self.delivery = GitDeliveryManager(self.workspaces, self.quality)
        self.provider = FakeProvider(self.workspace["base_commit"], self.workspace["base_commit"])
        # Simulate an already-pushed task commit on the provider.
        wt = Path(self.workspace["worktree_path"])
        (wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        git(wt, "add", "app.py")
        git(wt, "commit", "-m", "implement task")
        self.head = git(wt, "rev-parse", "HEAD")
        self.provider.refs[self.workspace["branch"]] = self.head
        self.manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        self.evidence = self.quality.ingest(
            tenant_id="tenant-a", workspace_id=self.workspace["workspace_id"],
            test_run_id="run-1", junit_xml=PASS_XML)
        self.review = self.delivery.submit_for_review(
            manifest_id=self.manifest["manifest_id"], tenant_id="tenant-a",
            author_id="author", quality_evidence_id=self.evidence["evidence_id"])
        self.delivery.decide_review(
            review_id=self.review["review_id"], tenant_id="tenant-a",
            reviewer_id="reviewer", approved=True)
        self.manager = GitHubHandoffManager(self.delivery, self.quality, self.provider)

    def tearDown(self):
        self.temp.cleanup()

    def handoff(self):
        return self.manager.create_draft_pull_request(
            manifest_id=self.manifest["manifest_id"],
            review_id=self.review["review_id"],
            tenant_id="tenant-a", repository="repo-a",
            base_branch="main", title="Implement task",
            summary="Deliver the approved change.")

    def test_creates_draft_pr_only_after_quality_and_independent_review(self):
        result = self.handoff()
        self.assertEqual(result["status"], "draft_pr_created")
        self.assertEqual(result["pr_number"], 42)
        self.assertEqual(result["expected_head_sha"], self.head)
        self.assertTrue(self.provider.created[0]["draft"])
        self.assertIn(self.manifest["change_set_sha256"], self.provider.created[0]["body"])

    def test_idempotent_handoff_does_not_create_duplicate_pr(self):
        first = self.handoff()
        second = self.handoff()
        self.assertEqual(first["handoff_id"], second["handoff_id"])
        self.assertEqual(len(self.provider.created), 1)

    def test_remote_head_mismatch_blocks_handoff(self):
        self.provider.refs[self.workspace["branch"]] = "f" * 40
        with self.assertRaises(RuntimeError):
            self.handoff()
        self.assertEqual(self.provider.created, [])

    def test_behind_base_blocks_handoff(self):
        self.provider.comparison["behind_by"] = 1
        with self.assertRaises(RuntimeError):
            self.handoff()
        self.assertEqual(self.provider.created, [])

    def test_equal_refs_do_not_create_empty_pull_request(self):
        self.provider.comparison["status"] = "identical"
        self.provider.comparison["ahead_by"] = 0
        with self.assertRaises(RuntimeError):
            self.handoff()
        self.assertEqual(self.provider.created, [])

    def test_unapproved_review_blocks_handoff(self):
        # Create a fresh review state that has not been approved.
        manifest = self.delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        review = self.delivery.submit_for_review(
            manifest_id=manifest["manifest_id"], tenant_id="tenant-a",
            author_id="author", quality_evidence_id=self.evidence["evidence_id"])
        with self.assertRaises(PermissionError):
            self.manager.create_draft_pull_request(
                manifest_id=manifest["manifest_id"], review_id=review["review_id"],
                tenant_id="tenant-a", repository="repo-a", base_branch="main",
                title="Not approved")
        self.assertEqual(self.provider.created, [])

    def test_cross_tenant_cannot_read_handoff(self):
        result = self.handoff()
        with self.assertRaises(PermissionError):
            self.manager.get_handoff(result["handoff_id"], "tenant-b")


if __name__ == "__main__":
    unittest.main()
