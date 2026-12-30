"""Tests for LAB-005I-03 Agent Node CLI bootstrap."""
import json
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.node_cli import _load_config, _save_config, _resolve_runtime_env, preflight_report


class AgentNodeCliConfigTests(unittest.TestCase):
    def test_loads_valid_non_secret_config(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "node.json"
            config = {
                "server_url": "https://mindos.example.com",
                "tenant_id": "tenant-a",
                "runtime_id": "codex",
                "runtime_version": "1.0",
                "capabilities": ["coding"],
                "workspace_root": str(Path(temp) / "worktrees"),
                "state_db": str(Path(temp) / "state.sqlite3"),
                "repositories": [{
                    "repository_id": "repo-a", "project_id": "project-a",
                    "local_path": str(Path(temp) / "repo"), "default_branch": "main",
                }],
                "coding_agent": {
                    "executable": "/usr/bin/codex",
                    "argv_template": ["exec", "{workspace}", "{prompt}"],
                },
            }
            path.write_text(json.dumps(config), encoding="utf-8")
            loaded_path, loaded = _load_config(path)
            self.assertEqual(loaded_path, path.resolve())
            self.assertEqual(loaded["runtime_id"], "codex")

    def test_rejects_missing_required_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "node.json"
            path.write_text('{"server_url":"https://example.com"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing required fields"):
                _load_config(path)

    def test_runtime_secrets_are_resolved_from_keyring_provider(self):
        class FakeStore:
            def get(self, account):
                self.account = account
                return "runtime-secret-value"

        store = FakeStore()
        env = _resolve_runtime_env({
            "extra_env": {"LANG": "C.UTF-8"},
            "secret_env": {"OPENAI_API_KEY": "codex-key"},
        }, secret_store=store)
        self.assertEqual(env, {
            "LANG": "C.UTF-8", "OPENAI_API_KEY": "runtime-secret-value"})
        self.assertEqual(store.account, "codex-key")

    def test_runtime_config_rejects_plaintext_secret_values(self):
        with self.assertRaisesRegex(ValueError, "OS Keyring"):
            _resolve_runtime_env({
                "extra_env": {"OPENAI_API_KEY": "do-not-store-here"}})

    def test_preflight_reports_repository_drift_and_runtime_readiness(self):
        class FakeRunner:
            def list_agents(self):
                return [{"agent_id": "codex", "executable": "codex"}]

        class FakeWorker:
            node_id = "node-a"
            tenant_id = "tenant-a"
            runtime_id = "codex"
            coding_runner = FakeRunner()
            sandbox_runner = None

        class FakeManager:
            def __init__(self, root):
                self.root = root
                self.repositories = {"repo-a": {}}

            def inspect_repository(self, repository_id, *, tenant_id):
                return {
                    "project_id": "project-a", "default_branch": "main",
                    "head_commit": "abc123", "working_tree_clean": False,
                }

        with tempfile.TemporaryDirectory() as temp:
            report = preflight_report(FakeWorker(), FakeManager(Path(temp)))
        self.assertEqual(report["node_id"], "node-a")
        self.assertEqual(report["repositories"][0]["repository_id"], "repo-a")
        self.assertFalse(report["repositories"][0]["working_tree_clean"])
        self.assertTrue(report["workspace_root_writable"])
        self.assertTrue(report["warnings"])

    def test_save_config_does_not_add_credentials_and_restricts_posix_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "node.json"
            _save_config(path, {"node_id": "node-a", "instance_id": "instance-a"})
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("node_secret", saved)
            self.assertNotIn("password", saved)
            if hasattr(path.stat(), "st_mode"):
                import os
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
