"""Static safety tests for the Linux Agent Node installer."""
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LinuxInstallerSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.install_script = (ROOT / "deploy/agent-node/linux/install.sh").read_text()
        cls.uninstall_script = (ROOT / "deploy/agent-node/linux/uninstall.sh").read_text()

    def test_installer_preserves_existing_node_config(self):
        self.assertIn('if [[ -e "$ETC_DIR/$INSTANCE.json" ]]', self.install_script)
        self.assertIn("It will not be overwritten", self.install_script)

    def test_installer_uses_versioned_release_and_atomic_current_switch(self):
        self.assertIn('RELEASES_DIR="$PREFIX/releases"', self.install_script)
        self.assertIn('mv -Tf "$TMP_LINK" "$PREFIX/current"', self.install_script)
        self.assertIn(".install-complete", self.install_script)

    def test_installer_does_not_write_node_secret_to_config(self):
        self.assertIn("Do not place Node credentials or passwords in config JSON", self.install_script)
        self.assertIn('d.get("node_id") and d.get("instance_id")', self.install_script)

    def test_uninstall_preserves_config_keyring_and_work_data(self):
        self.assertIn('rm -f "/opt/mindos-agent/current"', self.uninstall_script)
        self.assertNotIn('rm -rf "/var/lib/mindos-agent"', self.uninstall_script)
        self.assertNotIn('rm -rf "/etc/mindos-agent"', self.uninstall_script)
        self.assertIn("OS Keyring credentials", self.uninstall_script)
        self.assertIn("SQLite state and Worktrees", self.uninstall_script)


if __name__ == "__main__":
    unittest.main()
