"""Static safety checks for cross-platform Agent Node installer scripts."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CrossPlatformInstallerTests(unittest.TestCase):
    def read(self, path):
        return (ROOT / path).read_text(encoding="utf-8")

    def test_windows_installer_preserves_config_and_requires_service_identity(self):
        script = self.read("deploy/agent-node/windows/install.ps1")
        self.assertIn("Preserving existing config", script)
        self.assertIn("ServiceAccount", script)
        self.assertIn('$instanceRoot="$Root\\instances\\$Instance"', script)
        self.assertIn('<startmode>Manual</startmode>', script)
        self.assertIn('$current="$instanceRoot\\current"', script)
        self.assertIn("WinSW", script)
        self.assertIn(".install-complete", script)
        self.assertNotIn("LocalSystem", script)

    def test_windows_uninstaller_preserves_programdata(self):
        script = self.read("deploy/agent-node/windows/uninstall.ps1")
        self.assertNotIn("Remove-Item $env:ProgramData", script)
        self.assertIn("Credential Manager entries", script)
        self.assertIn("Other Agent Node services remain", script)
        self.assertIn('$instanceRoot="$Root\\instances\\$Instance"', script)

    def test_macos_installer_uses_per_instance_launchd_and_keychain_warning(self):
        script = self.read("deploy/agent-node/macos/install.sh")
        self.assertIn("com.mizhike.mindos-agent-node.$INSTANCE.plist", script)
        self.assertIn("--service-user", script)
        self.assertIn("Keychain", script)
        self.assertIn("Preserving existing config", script)
        self.assertIn('INSTANCE_ROOT="$PREFIX/instances/$INSTANCE"', script)
        self.assertIn('ln -sfn "../../releases/$SHA" "$INSTANCE_ROOT/current"', script)
        self.assertIn('$INSTANCE_ROOT/current', script)

    def test_macos_uninstaller_preserves_support_directory(self):
        script = self.read("deploy/agent-node/macos/uninstall.sh")
        self.assertNotIn('rm -rf "/Library/Application Support/MindOSAgent"', script)
        self.assertIn("Keychain credentials", script)
        self.assertIn("Other Agent Node launchd instances remain", script)
        self.assertIn('PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"', script)
        self.assertIn('launchctl bootout system "$PLIST"', script)
        self.assertIn('rm -f "$PLIST"', script)
        self.assertNotIn('PLIST=""', script)
        self.assertIn('INSTANCE_ROOT="/opt/mindos-agent/instances/$INSTANCE"', script)
        self.assertIn('PLIST="/Library/LaunchDaemons/com.mizhike.mindos-agent-node.$INSTANCE.plist"', script)
        self.assertIn('launchctl bootout system "$PLIST"', script)
        self.assertIn('rm -f "$PLIST"', script)
        self.assertNotIn('PLIST=""', script)
        self.assertIn("OTHER_PLISTS=", script)


if __name__ == "__main__":
    unittest.main()
