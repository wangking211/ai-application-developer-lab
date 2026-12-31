"""Tests for LAB-005I-03 Agent Node CLI bootstrap."""
import json
import contextlib
import io
from unittest.mock import patch, Mock
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.node_cli import _load_config, _save_config, _resolve_runtime_env, preflight_report, run, maintenance_status, main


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

    def test_runtime_probe_reports_match_without_keyring_or_worker(self):
        from lab_app.agent.node_cli import runtime_probe,_runtime_template
        from lab_app.agent.runtime_discovery import RuntimeDiscoveryResult
        config={"runtime_id":"codex","runtime_version":"0.77.0",
                "coding_agent":{"executable":"codex","npm_package_root":"trusted-package"}}
        result=RuntimeDiscoveryResult("codex",True,"private-local-path","0.77.0","detected",
                                      launch_kind="npm_node",package_version="0.77.0")
        with patch("lab_app.agent.node_cli._load_config",return_value=(None,config)), \
             patch("lab_app.agent.node_cli.discover_runtime",return_value=result) as discover, \
             patch("lab_app.agent.node_cli.OSSecretStore") as store, \
             patch("lab_app.agent.node_cli.build_worker") as worker:
            report=runtime_probe("unused")
            self.assertTrue(report["configured_version_matches"])
            self.assertNotIn("private-local-path",json.dumps(report))
            store.assert_not_called();worker.assert_not_called()
            discover.assert_called_once_with("codex",executable="codex",
                npm_package_root="trusted-package",node_executable=None)
        self.assertEqual(_runtime_template("codex",{})[-2:],("--","{prompt}"))
        self.assertEqual(_runtime_template("opencode",{})[0],"run")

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

    def test_run_rejects_builtin_identity_before_worker_or_secret_access(self):
        output = io.StringIO()
        with patch("lab_app.agent.node_cli.process_identity",
                   return_value={"kind": "windows_token_sid", "value": "S-1-5-18"}), \
             patch("lab_app.agent.node_cli.service_identity_status",
                   return_value="builtin_service_account_refused"), \
             patch("lab_app.agent.node_cli.build_worker") as build, \
             contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, "service identity rejected"):
                run("unused.json")
        build.assert_not_called()
        event = json.loads(output.getvalue())
        self.assertEqual(event["kind"], "agent_node_startup_refused")
        self.assertEqual(event["credential_resolution"], "not_checked")

    def test_run_emits_startup_evidence_only_after_worker_build(self):
        worker = Mock(node_id="node-a", instance_id="instance-a")
        output = io.StringIO()
        with patch("lab_app.agent.node_cli.process_identity",
                   return_value={"kind": "posix_effective_uid", "value": "501"}), \
             patch("lab_app.agent.node_cli.service_identity_status", return_value="non_root"), \
             patch("lab_app.agent.node_cli.build_worker", return_value=(worker, None, None)), \
             patch("signal.signal"), contextlib.redirect_stdout(output):
            run("unused.json")
        event = json.loads(output.getvalue())
        self.assertEqual(event["kind"], "agent_node_startup_local_evidence")
        self.assertEqual(event["node_credential_resolution"], "passed")
        self.assertEqual(event["server_readiness"], "not_checked")
        self.assertNotIn("node-a", output.getvalue())
        worker.run_forever.assert_called_once()

    def test_maintenance_query_uses_enrolled_identity_and_does_not_build_worker(self):
        config = {"node_id": "node-a", "instance_id": "instance-a",
                  "server_url": "https://example.invalid"}
        raw = {"node_id": "node-a", "instance_id": "instance-a",
               "maintenance_active": True, "maintenance_id": "a" * 32,
               "reserved_slots": 0, "active_tasks": 0, "drained": True,
               "unexpected": "do-not-print"}
        with patch("lab_app.agent.node_cli._load_config", return_value=(None, config)), \
             patch("lab_app.agent.node_cli.OSSecretStore") as store, \
             patch("lab_app.agent.node_cli.AgentNodeApiClient") as client, \
             patch("lab_app.agent.node_cli.build_worker") as build:
            store.return_value.get.return_value = "secret-not-for-report"
            client.return_value.maintenance_status.return_value = raw
            report = maintenance_status("unused.json")
            self.assertTrue(report["drained"])
            self.assertNotIn("do-not-print", json.dumps(report))
            self.assertNotIn("secret-not-for-report", json.dumps(report))
            client.return_value.maintenance_status.assert_called_once_with(instance_id="instance-a")
            build.assert_not_called()
            raw["active_tasks"] = 1
            with self.assertRaisesRegex(ValueError, "inconsistent maintenance status"):
                maintenance_status("unused.json")
            raw.update(active_tasks=0, held_reservations=1)
            with self.assertRaisesRegex(ValueError, "inconsistent maintenance status"):
                maintenance_status("unused.json")
            raw["drained"] = False
            held = maintenance_status("unused.json")
            self.assertEqual(held["held_reservations"], 1)
            self.assertFalse(held["drained"])

    def test_maintenance_cli_requires_exact_drained_generation(self):
        with patch("lab_app.agent.node_cli.maintenance_status",
                   return_value={"maintenance_id": "a" * 32, "drained": True}), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["maintenance-status", "--config", "unused",
                                   "--maintenance-id", "a" * 32]), 0)
            self.assertEqual(main(["maintenance-status", "--config", "unused",
                                   "--maintenance-id", "b" * 32]), 2)

    def test_execution_journal_status_is_read_only_without_credentials(self):
        from lab_app.agent.node_cli import execution_journal_status
        from lab_app.agent.execution_journal import ExecutionJournal,journal_path
        with tempfile.TemporaryDirectory() as temp:
            config={"tenant_id":"tenant-a","node_id":"node-a","instance_id":"instance-a",
                    "state_db":str(Path(temp)/"state.sqlite3")}
            with patch("lab_app.agent.node_cli._load_config",return_value=(None,config)), \
                 patch("lab_app.agent.node_cli.OSSecretStore") as secret, \
                 patch("lab_app.agent.node_cli.build_worker") as build:
                report=execution_journal_status("unused")
                self.assertFalse(report["initialized"])
                path=journal_path(config["state_db"])
                self.assertFalse(path.exists())
                journal=ExecutionJournal(path,tenant_id="tenant-a",node_id="node-a",instance_id="instance-a")
                with journal.worker_session():
                    op=journal.begin_claim()
                report=execution_journal_status("unused",operation_id=op)
                self.assertEqual(report["pending_count"],1)
                self.assertEqual(report["operation"]["phase"],"claim_pending")
                self.assertFalse(report["process_tree_verified"])
                secret.assert_not_called()
                build.assert_not_called()

    def test_execution_journal_cli_close_requires_modern_held_ledger_response(self):
        from lab_app.agent.node_cli import execution_journal_resolve
        from lab_app.agent.execution_journal import ExecutionJournal,journal_path
        with tempfile.TemporaryDirectory() as temp:
            config={"tenant_id":"tenant-a","node_id":"node-a","instance_id":"instance-a",
                    "state_db":str(Path(temp)/"state.sqlite3"),"server_url":"https://example.invalid"}
            journal=ExecutionJournal(journal_path(config["state_db"]),
                tenant_id="tenant-a",node_id="node-a",instance_id="instance-a")
            with journal.worker_session():
                op=journal.begin_claim()
            raw={"node_id":"node-a","instance_id":"instance-a","maintenance_active":True,
                 "maintenance_id":"c"*32,"reserved_slots":0,"active_tasks":0,"drained":True}
            args=dict(operation_id=op,maintenance_id="c"*32,evidence_ref="INC-001",
                confirm_service_disabled_and_stopped=True,confirm_all_processes_quiesced=True,
                confirm_side_effects_reviewed=True)
            with patch("lab_app.agent.node_cli._load_config",return_value=(None,config)), \
                 patch("lab_app.agent.node_cli.OSSecretStore"), \
                 patch("lab_app.agent.node_cli.AgentNodeApiClient") as client:
                client.return_value.maintenance_status.return_value=raw
                with self.assertRaisesRegex(ValueError,"ledger status required"):
                    execution_journal_resolve("unused",**args)
                self.assertEqual(journal.status()["pending_count"],1)
                raw["held_reservations"]=0
                receipt=execution_journal_resolve("unused",**args)
                self.assertFalse(receipt["server_mutated"])
                self.assertEqual(journal.status()["pending_count"],0)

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

