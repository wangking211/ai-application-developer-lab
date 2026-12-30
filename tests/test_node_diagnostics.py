"""Tests of non-mutating and redacted diagnostics; no real credentials used."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lab_app.agent.node_credentials import select_backend, credential_policy
from lab_app.agent.node_diagnostics import diagnose, identity_fingerprint, startup_evidence, service_identity_status


class BackendPolicyTests(unittest.TestCase):
    def test_native_windows_and_macos_ignore_configured_backend(self):
        native = SimpleNamespace(priority=5)
        for platform_name, module, class_name in [
            ("win32", "keyring.backends.Windows", "WinVaultKeyring"),
            ("darwin", "keyring.backends.macOS", "Keyring"),
        ]:
            with self.subTest(platform=platform_name):
                calls = []

                def importer(name):
                    calls.append(name)
                    return SimpleNamespace(**{class_name: lambda: native})

                self.assertIs(select_backend(platform_name, importer), native)
                self.assertEqual(calls, [module])

    def test_native_backend_unavailable_fails_closed(self):
        for platform in ("win32", "darwin"):
            with self.subTest(platform=platform):
                def unavailable(name):
                    raise ImportError(name)
                with self.assertRaises(ImportError):
                    select_backend(platform, unavailable)

    def test_windows_and_macos_privileged_service_identity_rejected(self):
        for sid in ("S-1-5-18", "S-1-5-19", "S-1-5-20"):
            self.assertEqual(service_identity_status("win32",
                {"kind": "windows_token_sid", "value": sid}), "builtin_service_account_refused")
        self.assertEqual(service_identity_status("darwin",
            {"kind": "posix_effective_uid", "value": "0"}), "root_refused")
        self.assertEqual(service_identity_status("win32",
            {"kind": "unavailable", "value": None}), "unavailable")
        self.assertEqual(service_identity_status("win32",
            {"kind": "windows_token_sid", "value": "S-1-5-21-123-1001"}), "non_builtin")

    def test_disabled_backend_refused(self):
        with self.assertRaises(RuntimeError):
            select_backend("win32", lambda name:
                           SimpleNamespace(WinVaultKeyring=lambda: SimpleNamespace(priority=0)))


class LocalDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = self.root / "node.json"
        self.db = self.root / "state.sqlite"
        self.workspace = self.root / "worktrees"
        self.data = {
            "server_url": "https://example.invalid",
            "tenant_id": "tenant", "node_id": "node-a", "instance_id": "instance-a",
            "runtime_id": "codex", "runtime_version": "1", "capabilities": ["coding"],
            "workspace_root": str(self.workspace), "state_db": str(self.db),
            "repositories": [],
            "coding_agent": {"executable": sys.executable, "argv_template": ["-V"],
                             "secret_env": {"OPENAI_API_KEY": "private-account"}},
        }
        self.write()

    def write(self):
        self.config.write_text(json.dumps(self.data), encoding="utf-8")

    def test_default_does_not_read_credentials_or_initialize_workspace_database(self):
        before = self.config.read_bytes()
        def forbidden():
            self.fail("credential access without opt-in")
        report = diagnose(str(self.config), store_factory=forbidden)
        self.assertTrue(report["local_checks_passed"], report)
        self.assertEqual(report["credential_probe"], "not_requested")
        self.assertEqual(report["server_readiness"], "not_checked")
        self.assertEqual(report["state_db_status"], "not_initialized")
        self.assertFalse(self.db.exists())
        self.assertFalse(self.workspace.exists())
        self.assertEqual(self.config.read_bytes(), before)

    def test_probe_reads_but_never_echoes_secret_or_account(self):
        calls = []
        class FakeStore:
            def get(self, name):
                calls.append(name)
                return "DO-NOT-ECHO-SECRET"
        self.db.write_bytes(b"not a database")
        report = diagnose(str(self.config), probe_credentials=True, store_factory=FakeStore)
        self.assertEqual(calls, ["node-a", "private-account"])
        self.assertEqual(report["credential_probe"], "readable")
        self.assertEqual(report["runtime_credential_probe"], "readable")
        self.assertTrue(report["local_checks_passed"])
        self.assertEqual(self.db.read_bytes(), b"not a database")
        serialized = json.dumps(report)
        for confidential in ("DO-NOT-ECHO-SECRET", "private-account", "node-a", "instance-a",
                             str(self.root), "https://example.invalid"):
            self.assertNotIn(confidential, serialized)

    def test_backend_failure_is_redacted_and_fails_closed(self):
        def fail():
            raise RuntimeError("LEAK-ME-NOT")
        report = diagnose(str(self.config), probe_credentials=True, store_factory=fail)
        self.assertFalse(report["local_checks_passed"])
        self.assertEqual(report["credential_probe"], "backend_unavailable")
        self.assertNotIn("LEAK-ME-NOT", json.dumps(report))

    def test_missing_runtime_credential_is_not_ready(self):
        class FakeStore:
            def get(self, name):
                if name == "node-a":
                    return "secret"
                raise KeyError("secret-account-leak")
        report = diagnose(str(self.config), probe_credentials=True, store_factory=FakeStore)
        self.assertEqual(report["credential_probe"], "readable")
        self.assertEqual(report["runtime_credential_probe"], "unavailable")
        self.assertFalse(report["local_checks_passed"])
        self.assertNotIn("secret-account-leak", json.dumps(report))

    def test_invalid_plaintext_config_is_not_printed(self):
        self.data["node_secret"] = "plain-secret"
        self.write()
        report = diagnose(str(self.config), probe_credentials=True,
                          store_factory=lambda: self.fail("must not probe"))
        self.assertFalse(report["local_checks_passed"])
        self.assertNotIn("plain-secret", json.dumps(report))
        self.assertIn("plaintext_config_credential", report["issues"])

    def test_nonexistent_config_is_structured_failure(self):
        report = diagnose(str(self.root / "private-file"))
        self.assertFalse(report["local_checks_passed"])
        self.assertNotIn("private-file", json.dumps(report))

    def test_startup_evidence_correlates_identity_without_claiming_server_ready(self):
        with patch("lab_app.agent.node_diagnostics.process_identity",
                   return_value={"kind": "posix_effective_uid", "value": "501"}):
            event = startup_evidence("node-a", "instance-a")
        self.assertEqual(event["identity_fingerprint"], identity_fingerprint("node-a", "instance-a"))
        self.assertNotEqual(event["identity_fingerprint"], identity_fingerprint("node-a", "instance-b"))
        self.assertEqual(event["node_credential_resolution"], "passed")
        self.assertEqual(event["server_readiness"], "not_checked")
        self.assertNotIn("node-a", json.dumps(event))


if __name__ == "__main__":
    unittest.main()
