import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.tool_router import ActorContext
from lab_app.agent.workspace import (
    WorkspaceManager, build_workspace_tool_router,
    create_workspace_for_approved_delivery,
)
from lab_app.agent.software_team import run_software_team, decide_software_delivery


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.repo = self.base / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "LAB Test")
        git(self.repo, "config", "user.email", "lab@example.invalid")
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        git(self.repo, "add", "README.md", "src/app.py")
        git(self.repo, "commit", "-m", "initial")
        self.manager = WorkspaceManager(self.base / "workspaces")
        self.manager.register_repository(
            repository_id="repo-1", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
            default_branch="main",
        )
        self.record = self.manager.create_worktree(
            repository_id="repo-1", tenant_id="tenant-a",
            project_id="project-a", task_id="implement-api",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_repository_inspection_and_isolated_worktree(self):
        info = self.manager.inspect_repository("repo-1", tenant_id="tenant-a")
        self.assertTrue(info["working_tree_clean"])
        self.assertEqual(info["head_commit"], self.record["base_commit"])
        self.assertTrue(Path(self.record["worktree_path"]).is_dir())
        self.assertEqual(self.record["branch"].split("/")[0], "lab")
        self.assertEqual(git_output(self.record["worktree_path"], "branch", "--show-current"),
                         self.record["branch"])

    def test_workspace_reads_and_writes_only_inside_worktree(self):
        read = self.manager.read_file(
            workspace_id=self.record["workspace_id"], tenant_id="tenant-a",
            relative_path="src/app.py",
        )
        self.assertEqual(read["content"], "VALUE = 1\n")
        result = self.manager.write_file(
            workspace_id=self.record["workspace_id"], tenant_id="tenant-a",
            relative_path="src/app.py", content="VALUE = 2\n",
        )
        self.assertTrue(result["written"])
        self.assertEqual((Path(self.record["worktree_path"]) / "src/app.py").read_text(),
                         "VALUE = 2\n")
        self.assertEqual((self.repo / "src/app.py").read_text(), "VALUE = 1\n")

    def test_export_publication_changes_is_bounded_and_preserves_deletions(self):
        root = Path(self.record["worktree_path"])
        (root / "src" / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        (root / "src" / "new.py").write_text("NEW = True\n", encoding="utf-8")
        (root / "README.md").unlink()
        changes = self.manager.export_publication_changes(
            workspace_id=self.record["workspace_id"], tenant_id="tenant-a",
            project_id="project-a", repository_id="repo-1",
            expected_base_commit=self.record["base_commit"])
        by_path = {item["path"]: item for item in changes}
        self.assertEqual(by_path["src/app.py"]["content"], "VALUE = 2\n")
        self.assertEqual(by_path["src/new.py"]["content"], "NEW = True\n")
        self.assertIsNone(by_path["README.md"]["content"])
        self.assertEqual(by_path["README.md"]["mode"], "100644")

    def test_export_publication_changes_rejects_binary_and_cross_tenant(self):
        root = Path(self.record["worktree_path"])
        (root / "src" / "binary.bin").write_bytes(b"\xff\xfe")
        with self.assertRaises(ValueError):
            self.manager.export_publication_changes(
                workspace_id=self.record["workspace_id"], tenant_id="tenant-a",
                project_id="project-a", repository_id="repo-1",
                expected_base_commit=self.record["base_commit"])
        with self.assertRaises(PermissionError):
            self.manager.export_publication_changes(
                workspace_id=self.record["workspace_id"], tenant_id="tenant-b",
                project_id="project-a", repository_id="repo-1",
                expected_base_commit=self.record["base_commit"])

    def test_cross_tenant_and_wrong_project_are_rejected(self):
        with self.assertRaises(PermissionError):
            self.manager.read_file(workspace_id=self.record["workspace_id"],
                                   tenant_id="tenant-b", relative_path="README.md")
        with self.assertRaises(PermissionError):
            self.manager.create_worktree(repository_id="repo-1", tenant_id="tenant-a",
                                         project_id="project-b", task_id="other")

    def test_path_traversal_absolute_and_windows_paths_are_rejected(self):
        for path in ("../outside.txt", "/etc/passwd", "src/../../outside", r"src\\app.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.manager.read_file(workspace_id=self.record["workspace_id"],
                                        tenant_id="tenant-a", relative_path=path)

    def test_sensitive_and_git_metadata_paths_are_blocked(self):
        for path in (".git/config", ".env", ".env.production", "src/id_rsa",
                     ".ssh/key", ".aws/credentials"):
            with self.subTest(path=path), self.assertRaises(PermissionError):
                self.manager.read_file(workspace_id=self.record["workspace_id"],
                                        tenant_id="tenant-a", relative_path=path)

    def test_symlinked_workspace_parent_is_rejected(self):
        root = self.base / "symlink-root"
        root.mkdir()
        outside = self.base / "outside-workspaces"
        outside.mkdir()
        (root / "tenant-a").symlink_to(outside, target_is_directory=True)
        manager = WorkspaceManager(root)
        manager.register_repository(
            repository_id="repo-1", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo,
            default_branch="main",
        )
        with self.assertRaises(PermissionError):
            manager.create_worktree(
                repository_id="repo-1", tenant_id="tenant-a",
                project_id="project-a", task_id="symlink-attack",
            )
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlink_escape_is_rejected(self):
        outside = self.base / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        link = Path(self.record["worktree_path"]) / "escape"
        link.symlink_to(outside)
        with self.assertRaises(PermissionError):
            self.manager.read_file(workspace_id=self.record["workspace_id"],
                                   tenant_id="tenant-a", relative_path="escape")

    def test_file_size_limits_and_parent_directory_requirement(self):
        with self.assertRaises(ValueError):
            self.manager.write_file(workspace_id=self.record["workspace_id"],
                                    tenant_id="tenant-a", relative_path="src/large.txt",
                                    content="x" * (256 * 1024 + 1))
        with self.assertRaises(ValueError):
            self.manager.write_file(workspace_id=self.record["workspace_id"],
                                    tenant_id="tenant-a", relative_path="missing/file.txt",
                                    content="hello")

    def test_tool_router_requires_independent_approval_for_write(self):
        registry = {self.record["workspace_id"]: self.record}
        router = build_workspace_tool_router(self.manager, registry)
        developer = ActorContext("dev-1", "tenant-a", ("developer",))
        approver = ActorContext("approver-1", "tenant-a", ("approver",))
        read = router.submit("workspace_read_file", {
            "workspace_id": self.record["workspace_id"], "relative_path": "src/app.py",
        }, developer)
        self.assertEqual(read["status"], "succeeded")
        pending = router.submit("workspace_write_file", {
            "workspace_id": self.record["workspace_id"],
            "relative_path": "src/app.py", "content": "VALUE = 9\n",
        }, developer)
        self.assertEqual(pending["status"], "awaiting_approval")
        self.assertEqual((Path(self.record["worktree_path"]) / "src/app.py").read_text(),
                         "VALUE = 1\n")
        done = router.decide(pending["approval_id"], approver, approved=True)
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual((Path(self.record["worktree_path"]) / "src/app.py").read_text(),
                         "VALUE = 9\n")
        self.assertEqual((self.repo / "src/app.py").read_text(), "VALUE = 1\n")

    def test_tool_router_denies_cross_tenant_workspace(self):
        router = build_workspace_tool_router(
            self.manager, {self.record["workspace_id"]: self.record})
        outsider = ActorContext("dev-2", "tenant-b", ("developer",))
        with self.assertRaises(PermissionError):
            router.submit("workspace_read_file", {
                "workspace_id": self.record["workspace_id"], "relative_path": "README.md",
            }, outsider)

    def test_approved_lab005a_delivery_creates_project_bound_worktree(self):
        delivery = run_software_team({
            "project_id": "project-a",
            "tenant_id": "tenant-a",
            "requester_id": "owner-1",
            "title": "Implement API endpoint",
            "goal": "Add one API endpoint.",
            "scope_in": ["endpoint"],
            "acceptance_criteria": ["endpoint returns expected response"],
        })
        decide_software_delivery(
            delivery,
            {"user_id": "reviewer-1", "tenant_id": "tenant-a",
             "roles": ["reviewer"]},
            approved=True,
        )
        created = create_workspace_for_approved_delivery(
            self.manager, delivery, repository_id="repo-1",
            tenant_id="tenant-a", task_id="implement-endpoint",
        )
        self.assertEqual(created["project_id"], "project-a")
        self.assertEqual(created["tenant_id"], "tenant-a")
        self.assertTrue(Path(created["worktree_path"]).is_dir())

    def test_unapproved_delivery_cannot_create_worktree(self):
        delivery = run_software_team({
            "project_id": "project-a",
            "tenant_id": "tenant-a",
            "requester_id": "owner-1",
            "title": "Implement API endpoint",
            "goal": "Add one API endpoint.",
            "scope_in": ["endpoint"],
            "acceptance_criteria": ["endpoint returns expected response"],
        })
        with self.assertRaises(PermissionError):
            create_workspace_for_approved_delivery(
                self.manager, delivery, repository_id="repo-1",
                tenant_id="tenant-a", task_id="must-not-run",
            )

    def test_cross_tenant_high_risk_write_never_enters_approval_queue(self):
        router = build_workspace_tool_router(
            self.manager, {self.record["workspace_id"]: self.record})
        outsider = ActorContext("lead-tenant-b", "tenant-b", ("engineering_lead",))
        with self.assertRaises(PermissionError):
            router.submit("workspace_write_file", {
                "workspace_id": self.record["workspace_id"],
                "relative_path": "README.md", "content": "unauthorized",
            }, outsider)
        self.assertEqual(len(router.approvals), 0)
        self.assertEqual(
            (Path(self.record["worktree_path"]) / "README.md").read_text(),
            "# Demo\n",
        )

    def test_worktree_can_be_removed_by_governed_manager(self):
        result = self.manager.remove_worktree(
            workspace_id=self.record["workspace_id"], tenant_id="tenant-a")
        self.assertEqual(result["status"], "removed")
        self.assertFalse(Path(self.record["worktree_path"]).exists())


def git_output(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, shell=False)
    return result.stdout.strip()


if __name__ == "__main__":
    unittest.main()
