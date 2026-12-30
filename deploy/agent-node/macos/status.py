#!/usr/bin/env python3
"""Read-only launchd/installation status. Never prints raw plist or launchctl output."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import stat
import subprocess
import sys

INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
RELEASE_RE = re.compile(r"^[a-f0-9]{12,64}(?:-upgrade\.[A-Za-z0-9]{8})?$")


def binding_status(path: Path, releases: Path) -> dict:
    result = {"status": "missing", "release_id": None, "install_complete": False}
    try:
        if not path.is_symlink():
            if path.exists():
                result["status"] = "not_symlink"
            return result
        target = path.resolve(strict=True)
        if target.parent != releases.resolve(strict=True) or not target.is_dir():
            result["status"] = "outside_release_root_or_invalid"
            return result
        result["status"] = "valid"
        result["release_id"] = target.name if RELEASE_RE.fullmatch(target.name) else "nonstandard"
        marker = target / ".install-complete"
        result["install_complete"] = marker.is_file() and not marker.is_symlink()
        if not (target / "venv/bin/python").is_file():
            result["status"] = "python_missing"
    except (OSError, RuntimeError, ValueError):
        result["status"] = "unresolved"
    return result


def launchd_snapshot(label: str) -> dict:
    try:
        p = subprocess.run(["/bin/launchctl", "print", label], capture_output=True,
                           text=True, errors="replace", timeout=10)
        if p.returncode != 0:
            # A failed query is not proof that the service is stopped.
            return {"status": "not_loaded_or_unavailable", "pid": None}
        state = re.search(r"^\s*state = ([a-zA-Z ]+)\s*$", p.stdout, re.M)
        pid = re.search(r"^\s*pid = ([0-9]+)\s*$", p.stdout, re.M)
        known = {"running", "waiting", "spawn scheduled", "exited", "not running"}
        value = state.group(1).strip() if state else ""
        return {"status": value if value in known else "loaded_state_unknown",
                "pid": int(pid.group(1)) if pid else None}
    except (OSError, subprocess.SubprocessError):
        return {"status": "query_unavailable", "pid": None}


def inspect_instance(instance: str, *, prefix: Path, support: Path, plist_dir: Path,
                     lock_path: Path, expected_user: str | None = None,
                     service_probe=launchd_snapshot, user_lookup=lambda name: pwd.getpwnam(name).pw_uid) -> dict:
    if not INSTANCE_RE.fullmatch(instance):
        raise ValueError("invalid instance")
    current = prefix / "instances" / instance / "current"
    label = "com.mizhike.mindos-agent-node." + instance
    plist = plist_dir / (label + ".plist")
    config = support / (instance + ".json")
    report = {
        "schema_version": 1, "kind": "agent_node_installation_status", "platform": "macos",
        "instance": instance, "current": binding_status(current, prefix / "releases"),
        "recovery_artifacts": {}, "lifecycle_lock_present": lock_path.exists(),
        "config_present": config.is_file() and not config.is_symlink(), "plist_valid": False,
        "registered_uid": None, "identity_non_root": False, "identity_match": "not_requested",
        "plist_permissions_secure": False,
        "credential_probe": "not_checked", "server_readiness": "not_checked",
    }
    for suffix in ("rollback", "next", "failed"):
        path = current.with_name(current.name + "." + suffix)
        if path.is_symlink() or path.exists():
            report["recovery_artifacts"][suffix] = binding_status(path, prefix / "releases")
    try:
        if plist.is_symlink():
            raise ValueError("invalid plist")
        with plist.open("rb") as f:
            data = plistlib.load(f)
        uid = user_lookup(data["UserName"])
        report["registered_uid"] = uid
        report["identity_non_root"] = uid != 0
        if expected_user is not None:
            report["identity_match"] = "match" if uid == user_lookup(expected_user) else "mismatch"
        info = plist.stat()
        report["plist_valid"] = (
            data.get("Label") == label and data.get("WorkingDirectory") == str(current)
            and data.get("ProgramArguments") == [
                str(current / "venv/bin/python"), "-m", "lab_app.agent.node_cli",
                "run", "--config", str(config)]
        )
        report["plist_permissions_secure"] = (info.st_uid == 0 and
            not (info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)))
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        if expected_user is not None:
            report["identity_match"] = "unavailable"
    report["service"] = service_probe("system/" + label)
    report["upgrade_journal_pending"] = os.path.lexists(current.parent / "upgrade.pending.json")
    report["recovery_required"] = bool(report["recovery_artifacts"]) or report["upgrade_journal_pending"]
    report["installation_checks_passed"] = (
        report["current"]["status"] == "valid" and report["current"]["install_complete"]
        and report["config_present"] and report["plist_valid"] and report["plist_permissions_secure"]
        and report["identity_non_root"]
        and report["identity_match"] in ("match", "not_requested")
        and not report["recovery_required"] and not report["lifecycle_lock_present"]
    )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--expected-service-user")
    args = parser.parse_args(argv)
    if sys.platform != "darwin" or not INSTANCE_RE.fullmatch(args.instance):
        print(json.dumps({"error": "macos_required_or_invalid_instance"}))
        return 2
    try:
        report = inspect_instance(
            args.instance, prefix=Path("/opt/mindos-agent"),
            support=Path("/Library/Application Support/MindOSAgent"),
            plist_dir=Path("/Library/LaunchDaemons"),
            lock_path=Path("/var/run/mindos-agent-node-lifecycle.lock"),
            expected_user=args.expected_service_user)
    except Exception:
        print(json.dumps({"error": "status_inspection_failed"}))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["installation_checks_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
