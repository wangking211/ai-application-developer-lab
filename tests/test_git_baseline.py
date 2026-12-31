"""Real Git base identity and Worktree drift tests, no provider or network."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from lab_app.agent.workspace import WorkspaceManager, require_commit_sha


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True,
                          capture_output=True, text=True, timeout=20).stdout.strip()


@unittest.skipUnless(shutil.which("git"), "requires Git")
class GitBaselineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="lab005-base-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "--initial-branch=main")
        git(self.repo, "config", "user.name", "LAB fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "base.txt").write_text("approved\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "approved")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.manager = WorkspaceManager(self.root / "worktrees")
        self.manager.register_repository(repository_id="repo", tenant_id="t", project_id="p",
                                         local_path=self.repo)

    def make(self, commit=None, base_ref=None):
        return self.manager.create_worktree(repository_id="repo", tenant_id="t",
            project_id="p", task_id="task", base_ref=base_ref or commit or self.base,
            expected_base_commit=commit or self.base)

    def verify(self, workspace_id, **overrides):
        kwargs = dict(tenant_id="t", project_id="p", repository_id="repo",
                      expected_base_commit=self.base)
        kwargs.update(overrides)
        return self.manager.verify_workspace_baseline(workspace_id, **kwargs)

    def test_approved_sha_survives_local_main_drift_and_uncommitted_edits(self):
        observed = self.manager.resolve_repository_baseline("repo", tenant_id="t", target_branch="main")
        self.assertEqual(observed["base_commit"], self.base)
        (self.repo / "base.txt").write_text("new main\n")
        git(self.repo, "commit", "-am", "drift")
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        record = self.make()
        path = Path(record["worktree_path"])
        self.assertEqual((path / "base.txt").read_text(), "approved\n")
        (path / "base.txt").write_text("candidate edit\n")
        self.assertEqual(self.verify(record["workspace_id"]), self.base)
        git(path, "commit", "-am", "unauthorized HEAD advance")
        with self.assertRaises(PermissionError):
            self.verify(record["workspace_id"])

    def test_missing_commit_or_moving_ref_does_not_create_worktree(self):
        with self.assertRaises((ValueError, RuntimeError, PermissionError)):
            self.make(commit="f"*40)
        with self.assertRaises(PermissionError):
            self.make(base_ref="main")
        self.assertEqual(self.manager.workspaces, {})
        self.assertEqual(len(git(self.repo, "worktree", "list", "--porcelain").split("worktree "))-1, 1)

    def test_branch_resolution_does_not_accept_tag_or_revision_expression(self):
        git(self.repo, "tag", "only-tag")
        for ref in ("only-tag", "HEAD", "main~1", "refs/heads/main"):
            with self.subTest(ref=ref):
                with self.assertRaises((ValueError, RuntimeError)):
                    self.manager.resolve_repository_baseline("repo", tenant_id="t", target_branch=ref)
        for value in ("main", "a"*39, "A"*40, "a"*41):
            with self.assertRaises(ValueError):
                require_commit_sha(value)

    def test_workspace_identity_is_scoped(self):
        record = self.make()
        for override in ({"project_id":"other"}, {"tenant_id":"other"}, {"repository_id":"other"},
                         {"expected_base_commit":"b"*40}):
            with self.subTest(override=override):
                with self.assertRaises(PermissionError):
                    self.verify(record["workspace_id"], **override)


if __name__ == "__main__":
    unittest.main()
