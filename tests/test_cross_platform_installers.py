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
        self.assertIn('$dataDir="$cfgDir\\data\\$Instance"', script)
        self.assertIn('icacls $nodeConfig', script)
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
        self.assertIn('INSTANCE_LOG_DIR="$APP_SUPPORT/logs/$INSTANCE"', script)
        self.assertIn('chown root:wheel "$APP_SUPPORT"', script)
        self.assertIn('ln -sfn "../../releases/$SHA" "$INSTANCE_ROOT/current"', script)
        self.assertIn('$INSTANCE_ROOT/current', script)

    def test_windows_upgrade_is_transactional_and_scoped_to_one_instance(self):
        script = self.read("deploy/agent-node/windows/upgrade.ps1")
        helper = self.read("deploy/agent-node/windows/upgrade-transaction.ps1")
        self.assertIn("PowerShell 7 or later is required", script)
        self.assertIn("uncommitted changes", script)
        self.assertIn("ValidateRange(5,300)", script)
        self.assertIn("git -C $Source archive", script)
        self.assertNotIn("Copy-Item", script)
        self.assertIn("Invoke-NodeUpgradeSwitch", script)
        self.assertIn("Start-Service", script)
        self.assertIn("Stop-Service", script)
        self.assertIn("previous binding was restored", helper)
        self.assertIn("ROLLBACK INCOMPLETE", helper)
        self.assertIn("current.rollback", helper)
        self.assertIn("current.failed", helper)
        self.assertIn('$serviceName="MindOSAgentNode-$Instance"', script)
        code = "\n".join(line for line in script.splitlines()
                         if not line.lstrip().startswith("#"))
        self.assertNotIn("node_cli check", code)
        self.assertIn("Service liveness passed", script)
        self.assertIn("Instance was stopped", script)

    def test_macos_upgrade_uses_instance_symlink_and_rollback(self):
        script = self.read("deploy/agent-node/macos/upgrade.sh")
        helper = self.read("deploy/agent-node/macos/upgrade-transaction.sh")
        self.assertIn('CURRENT="$INSTANCE_ROOT/current"', script)
        self.assertIn('switch_release "$CURRENT"', script)
        self.assertIn('launchctl bootstrap system "$PLIST"', script)
        self.assertIn('restoring previous release binding', helper)
        self.assertIn('trap rollback EXIT', helper)
        self.assertIn('os.replace(sys.argv[1],sys.argv[2])', helper)
        self.assertIn('sudo -u "$SERVICE_USER"', script)
        self.assertIn("uncommitted changes", script)
        self.assertIn("HEALTH_TIMEOUT >= 5", script)
        self.assertIn('git -C "$SOURCE" archive "$SHA"', script)
        self.assertNotIn('tee -a', script)
        code = "\n".join(line for line in script.splitlines()
                         if not line.lstrip().startswith("#"))
        self.assertNotIn("node_cli check", code)

    def test_lifecycle_operations_share_lock_and_do_not_delete_releases(self):
        for name in ("install", "uninstall", "upgrade"):
            windows = self.read(f"deploy/agent-node/windows/{name}.ps1")
            macos = self.read(f"deploy/agent-node/macos/{name}.sh")
            self.assertIn("lifecycle.lock", windows)
            self.assertIn("FileShare]::None", windows)
            self.assertIn("/var/run/mindos-agent-node-lifecycle.lock", macos)
            self.assertNotIn('Remove-Item $release -Recurse', windows)
            self.assertNotIn('rm -rf "$REL"', macos)
        self.assertNotIn('Remove-Item "$Root\\releases" -Recurse',
                         self.read("deploy/agent-node/windows/uninstall.ps1"))
        self.assertNotIn('rm -rf "/opt/mindos-agent/releases"',
                         self.read("deploy/agent-node/macos/uninstall.sh"))

    def test_pending_journal_blocks_every_lifecycle_entrypoint(self):
        for name in ("install", "uninstall", "upgrade"):
            for platform, ext in (("windows", "ps1"), ("macos", "sh")):
                self.assertIn("upgrade.pending.json", self.read(f"deploy/agent-node/{platform}/{name}.{ext}"))
        self.assertIn("upgrade_journal_pending", self.read("deploy/agent-node/windows/status.ps1"))
        self.assertIn("upgrade_journal_pending", self.read("deploy/agent-node/macos/status.py"))

    def test_running_upgrade_requires_maintenance_gate_before_service_switch(self):
        windows = self.read("deploy/agent-node/windows/upgrade.ps1")
        macos = self.read("deploy/agent-node/macos/upgrade.sh")
        self.assertIn("$MaintenanceId", windows)
        self.assertIn("$DrainConfirmedByOperator", windows)
        self.assertLess(windows.index("Running service requires MaintenanceId"),
                        windows.index("Invoke-NodeUpgradeSwitch -Current"))
        self.assertIn("maintenance-status --config", macos)
        self.assertIn("Server maintenance check failed; service was not stopped", macos)
        self.assertLess(macos.index("maintenance-status --config"), macos.index('switch_release "$CURRENT"'))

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


if __name__ == "__main__":
    unittest.main()


