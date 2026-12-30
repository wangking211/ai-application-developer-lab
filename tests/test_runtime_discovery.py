import unittest
from unittest.mock import patch
import sys

from lab_app.agent.runtime_discovery import discover_all, discover_runtime


class RuntimeDiscoveryTests(unittest.TestCase):
    @patch("lab_app.agent.runtime_discovery.shutil.which", return_value=None)
    def test_missing_runtime_is_reported_without_error(self, _which):
        result = discover_runtime("codex")
        self.assertFalse(result.available)
        self.assertEqual(result.status, "not_found")
        self.assertIsNone(result.executable)

    @patch("lab_app.agent.runtime_discovery.shutil.which", return_value=sys.executable)
    def test_existing_executable_is_probed_for_version(self, _which):
        result = discover_runtime("codex")
        self.assertTrue(result.available)
        self.assertEqual(result.status, "detected")
        self.assertEqual(result.executable, sys.executable)
        self.assertTrue(result.version)

    @patch("lab_app.agent.runtime_discovery.shutil.which", return_value=sys.executable)
    @patch("lab_app.agent.runtime_discovery.subprocess.run", side_effect=__import__("subprocess").TimeoutExpired("codex", 5))
    def test_probe_timeout_is_nonfatal(self, _run, _which):
        result = discover_runtime("opencode")
        self.assertTrue(result.available)
        self.assertEqual(result.status, "probe_timeout")
        self.assertIsNone(result.version)

    def test_unknown_runtime_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsupported Runtime"):
            discover_runtime("arbitrary-shell")

    def test_probe_timeout_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "timeout"):
            discover_runtime("codex", timeout_seconds=99)

    @patch("lab_app.agent.runtime_discovery.shutil.which", return_value=None)
    def test_discover_all_returns_only_supported_runtime_ids(self, _which):
        results = discover_all()
        self.assertEqual([item["runtime_id"] for item in results], ["codex", "opencode"])
        self.assertTrue(all(item["status"] == "not_found" for item in results))


if __name__ == "__main__":
    unittest.main()
