"""Real Git tests for sealed packages and independent worktree replay."""
import copy
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from lab_app.agent.change_package import capture_change_package, integrate_packages, validate_package
from lab_app.agent.workspace import WorkspaceManager
from test_git_baseline import git


@unittest.skipUnless(shutil.which("git") and os.name != "nt", "requires POSIX Git")
class ChangePackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "--initial-branch=main")
        git(self.repo, "config", "user.name", "CI")
        git(self.repo, "config", "user.email", "ci@example.invalid")
        (self.repo / "base.txt").write_bytes(b"base\n")
        (self.repo / "delete.txt").write_bytes(b"delete\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "base")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.scope = dict(tenant_id="tenant", project_id="project", run_id="run",
                          repository_id="repo", base_commit=self.base)
        self.managers = []
        for idx in range(3):
            clone = root / f"clone-{idx}"
            git(root, "clone", str(self.repo), str(clone))
            manager = WorkspaceManager(root / f"worktrees-{idx}")
            manager.register_repository(repository_id="repo", tenant_id="tenant",
                                        project_id="project", local_path=clone)
            self.managers.append(manager)

    def workspace(self, idx):
        manager = self.managers[idx]
        ws = manager.create_worktree(repository_id="repo", tenant_id="tenant", project_id="project",
                      task_id=f"task-{idx}", base_ref=self.base, expected_base_commit=self.base)
        identity = dict(self.scope, workspace_id=ws["workspace_id"], task_id=f"task-{idx}",
                        node_id=f"node-{idx}", instance_id=f"instance-{idx}",
                        fencing_token=1, execution_id=f"{idx+1:032x}")
        return manager, Path(ws["worktree_path"]), identity

    def capture(self, idx, changes):
        manager, root, identity = self.workspace(idx)
        changes(root)
        return root, capture_change_package(manager, identity=identity)

    def integrate(self, *packages):
        return integrate_packages(self.managers[2], scope=self.scope, packages=packages, task_id="test")

    def test_binary_untracked_modified_deleted_and_mode_replay(self):
        def a(root):
            (root / "base.txt").write_bytes(b"updated\n")
            (root / "delete.txt").unlink()
        def b(root):
            (root / "binary.bin").write_bytes(b"\x00\xff")
            (root / "script.sh").write_bytes(b"#!/bin/sh\n")
            (root / "script.sh").chmod(0o755)
            git(root, "add", "script.sh")
        ra, pa = self.capture(0, a)
        rb, pb = self.capture(1, b)
        self.assertEqual(validate_package(pa), pa["package_id"])
        result = self.integrate(pa, pb)
        self.assertEqual(result["status"], "ready_for_test")
        root = Path(result["workspace"]["worktree_path"])
        self.assertEqual((root / "base.txt").read_bytes(), b"updated\n")
        self.assertFalse((root / "delete.txt").exists())
        self.assertEqual((root / "binary.bin").read_bytes(), b"\x00\xff")
        self.assertTrue((root / "script.sh").stat().st_mode & 0o100)
        self.assertFalse((ra / "binary.bin").exists())
        self.assertEqual((rb / "base.txt").read_bytes(), b"base\n")
        self.assertEqual(git(root, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_conflict_before_workspace_creation(self):
        _, pa = self.capture(0, lambda root: (root / "base.txt").write_text("a"))
        _, pb = self.capture(1, lambda root: (root / "base.txt").write_text("b"))
        result = self.integrate(pa, pb)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflicts"][0]["paths"], ["base.txt", "base.txt"])
        self.assertEqual(len(self.managers[2].workspaces), 0)

    def test_tamper_and_wrong_scope_fail(self):
        _, pa = self.capture(0, lambda root: (root / "base.txt").write_text("a"))
        altered = copy.deepcopy(pa)
        altered["identity"]["run_id"] = "other"
        with self.assertRaises(PermissionError):
            validate_package(altered, expected=self.scope)
        with self.assertRaises(ValueError):
            validate_package(altered)
        altered = copy.deepcopy(pa)
        altered["changes"][0]["after"]["data"] = "Yg=="
        with self.assertRaises(ValueError):
            validate_package(altered)

    def test_protected_path_and_symlink_fail(self):
        manager, root, identity = self.workspace(0)
        (root / ".env").write_text("not exported")
        with self.assertRaises(PermissionError):
            capture_change_package(manager, identity=identity)
        (root / ".env").unlink()
        (root / "link").symlink_to(root / "base.txt")
        with self.assertRaises(ValueError):
            capture_change_package(manager, identity=identity)

    def test_large_file_fails_without_package(self):
        manager, root, identity = self.workspace(0)
        (root / "large").write_bytes(b"x" * (256 * 1024 + 1))
        with self.assertRaises(ValueError):
            capture_change_package(manager, identity=identity)
