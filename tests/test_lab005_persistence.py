import subprocess
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.git_delivery import GitDeliveryManager
from lab_app.agent.quality import QualityManager, QualityThresholds
from lab_app.agent.state_store import SQLiteStateStore
from lab_app.agent.workspace import WorkspaceManager


PASS_XML = """<testsuites><testsuite><testcase classname="unit" name="ok"/></testsuite></testsuites>"""
FAIL_XML = """<testsuites><testsuite><testcase classname="unit" name="bad"><failure message="assertion">expected 2</failure></testcase></testsuite></testsuites>"""


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False,
    ).stdout.strip()


class Lab005PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "state.db"
        self.store = SQLiteStateStore(self.db_path)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "LAB Test")
        git(self.repo, "config", "user.email", "lab@example.invalid")
        (self.repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-m", "initial")
        self.workspaces = WorkspaceManager(self.root / "workspaces", state_store=self.store)
        self.workspaces.register_repository(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", local_path=self.repo)
        self.workspace = self.workspaces.create_worktree(
            repository_id="repo-a", tenant_id="tenant-a",
            project_id="project-a", task_id="persist-task")
        wt = Path(self.workspace["worktree_path"])
        (wt / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        git(wt, "add", "app.py")
        git(wt, "commit", "-m", "task change")

    def tearDown(self):
        self.temp.cleanup()

    def test_workspace_quality_manifest_and_review_survive_manager_restart(self):
        quality = QualityManager(state_store=self.store)
        evidence = quality.ingest(
            tenant_id="tenant-a", workspace_id=self.workspace["workspace_id"],
            test_run_id="run-1", junit_xml=PASS_XML)
        delivery = GitDeliveryManager(self.workspaces, quality, state_store=self.store)
        manifest = delivery.create_manifest(
            workspace_id=self.workspace["workspace_id"], tenant_id="tenant-a")
        review = delivery.submit_for_review(
            manifest_id=manifest["manifest_id"], tenant_id="tenant-a",
            author_id="author-a", quality_evidence_id=evidence["evidence_id"])
        delivery.decide_review(
            review_id=review["review_id"], tenant_id="tenant-a",
            reviewer_id="reviewer-b", approved=True)

        restarted_store = SQLiteStateStore(self.db_path)
        restarted_workspaces = WorkspaceManager(
            self.root / "workspaces", state_store=restarted_store)
        restarted_quality = QualityManager(state_store=restarted_store)
        restarted_delivery = GitDeliveryManager(
            restarted_workspaces, restarted_quality, state_store=restarted_store)

        workspace = restarted_workspaces._workspace(
            self.workspace["workspace_id"], "tenant-a")
        self.assertEqual(workspace.branch, self.workspace["branch"])
        self.assertEqual(
            restarted_quality.get_evidence(evidence["evidence_id"], "tenant-a")["gate_status"],
            "passed")
        self.assertEqual(
            restarted_delivery.get_manifest(manifest["manifest_id"], "tenant-a")["status"],
            "approved_for_merge")
        self.assertEqual(
            restarted_delivery.get_review(review["review_id"], "tenant-a")["status"],
            "approved_for_merge")

    def test_repair_budget_survives_quality_manager_restart(self):
        first = QualityManager(max_repair_attempts=2, state_store=self.store)
        evidence = first.ingest(
            tenant_id="tenant-a", workspace_id=self.workspace["workspace_id"],
            test_run_id="failing-run", junit_xml=FAIL_XML)
        proposal = first.create_repair_proposal(
            evidence_id=evidence["evidence_id"], tenant_id="tenant-a")
        restarted = QualityManager(max_repair_attempts=2,
                                   state_store=SQLiteStateStore(self.db_path))
        loaded = restarted.get_evidence(evidence["evidence_id"], "tenant-a")
        second = restarted.create_repair_proposal(
            evidence_id=loaded["evidence_id"], tenant_id="tenant-a")
        self.assertEqual(proposal["attempt_number"], 1)
        self.assertEqual(second["attempt_number"], 2)
        with self.assertRaises(RuntimeError):
            restarted.create_repair_proposal(
                evidence_id=evidence["evidence_id"], tenant_id="tenant-a")


if __name__ == "__main__":
    unittest.main()
