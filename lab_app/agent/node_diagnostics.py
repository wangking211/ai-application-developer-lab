"""Non-mutating local diagnostics and redacted service startup evidence.

This module never constructs a worker, opens SQLite, executes a coding runtime,
enrolls, or contacts the API. Credential reads are opt-in and use the current
process identity, not an administrator's service configuration.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from lab_app.agent.node_credentials import OSSecretStore, credential_policy

SCHEMA_VERSION = 1
REQUIRED = ("server_url", "tenant_id", "runtime_id", "runtime_version",
            "capabilities", "workspace_root", "state_db", "repositories", "coding_agent")


def identity_fingerprint(node_id: str, instance_id: str) -> str:
    encoded = json.dumps([node_id, instance_id], ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def process_identity() -> dict:
    """Return actual effective UID or token SID (not an environment username)."""
    if sys.platform == "win32":
        try:
            import ctypes
            buffer = ctypes.create_unicode_buffer(32768)
            size = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
            if not 0 < size < len(buffer):
                raise OSError("system directory unavailable")
            result = subprocess.run(
                [str(Path(buffer.value) / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                check=True, capture_output=True, text=True, errors="replace", timeout=5,
            )
            for row in csv.reader(result.stdout.splitlines()):
                if len(row) == 2 and re.fullmatch(r"S-1-(?:[0-9]+-)*[0-9]+", row[1], re.I):
                    return {"kind": "windows_token_sid", "value": row[1]}
        except Exception:
            pass
        return {"kind": "unavailable", "value": None}
    if hasattr(os, "geteuid"):
        return {"kind": "posix_effective_uid", "value": str(os.geteuid())}
    return {"kind": "unavailable", "value": None}



def service_identity_status(platform_name: str, identity: dict) -> str:
    if platform_name == "win32":
        if identity.get("kind") != "windows_token_sid" or not identity.get("value"):
            return "unavailable"
        if identity["value"] in ("S-1-5-18", "S-1-5-19", "S-1-5-20"):
            return "builtin_service_account_refused"
        return "non_builtin"
    if platform_name == "darwin":
        if identity.get("kind") != "posix_effective_uid" or identity.get("value") is None:
            return "unavailable"
        return "root_refused" if identity["value"] == "0" else "non_root"
    return "not_enforced_on_this_platform"

def _path_status(raw, kind: str) -> str:
    if not isinstance(raw, str) or not raw:
        return "invalid"
    try:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            return "relative_path"
        if kind == "workspace":
            if path.is_dir():
                return "accessible" if os.access(path, os.R_OK | os.W_OK | os.X_OK) else "inaccessible"
        elif path.is_file():
            return "accessible" if os.access(path, os.R_OK | os.W_OK) else "inaccessible"
        if path.exists() or path.is_symlink():
            return "wrong_type"
        # No mkdir, file open, SQLite connection, or write probe.
        if path.parent.is_dir() and os.access(path.parent, os.W_OK | os.X_OK):
            return "not_initialized"
        return "missing_or_inaccessible_parent"
    except (OSError, RuntimeError, ValueError):
        return "inaccessible"


def _runtime_status(coding,runtime_id) -> str:
    if not isinstance(coding, dict):
        return "invalid"
    executable = coding.get("executable")
    argv = coding.get("argv_template")
    if not isinstance(executable,str) or not executable:
        return "invalid"
    if argv is not None and (not isinstance(argv,(list,tuple)) or any(not isinstance(item,str) for item in argv)):
        return "invalid"
    try:
        from lab_app.agent.runtime_launch import resolve_launch,RuntimeLaunchError
        resolve_launch(runtime_id,executable,npm_package_root=coding.get("npm_package_root"),
                       node_executable=coding.get("node_executable"))
        return "found"
    except FileNotFoundError:
        return "not_found"
    except (RuntimeLaunchError,OSError,ValueError):
        return "invalid"


def diagnose(config_path: str, *, probe_credentials: bool = False,
             store_factory=OSSecretStore) -> dict:
    report = {
        "schema_version": SCHEMA_VERSION,
        "kind": "agent_node_local_diagnostics",
        "platform": sys.platform,
        "process_identity": process_identity(),
        "credential_policy": credential_policy(sys.platform),
        "credential_probe": "not_requested",
        "runtime_credential_probe": "not_requested",
        "identity_fingerprint": None,
        "config_status": "invalid",
        "workspace_status": "not_checked",
        "state_db_status": "not_checked",
        "runtime_status": "not_checked",
        "local_checks_passed": False,
        "server_readiness": "not_checked",
        "issues": [],
    }
    issues = report["issues"]
    report["service_identity_policy"] = service_identity_status(sys.platform, report["process_identity"])
    if report["service_identity_policy"] in ("unavailable", "builtin_service_account_refused", "root_refused"):
        issues.append("service_identity_policy_failed")
    try:
        data = json.loads(Path(config_path).expanduser().read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(key not in data for key in REQUIRED):
            raise ValueError("invalid schema")
        if any(key in data for key in ("node_secret", "password")):
            issues.append("plaintext_config_credential")
            return report
    except (OSError, UnicodeError, ValueError, RuntimeError):
        issues.append("config_invalid_or_unreadable")
        return report
    report["config_status"] = "required_fields_present"
    node, instance = data.get("node_id"), data.get("instance_id")
    enrolled = all(isinstance(value, str) and value.strip() for value in (node, instance))
    if enrolled:
        report["identity_fingerprint"] = identity_fingerprint(node, instance)
    else:
        issues.append("not_enrolled")
    report["workspace_status"] = _path_status(data["workspace_root"], "workspace")
    report["state_db_status"] = _path_status(data["state_db"], "db")
    for field in ("workspace_status", "state_db_status"):
        if report[field] not in ("accessible", "not_initialized"):
            issues.append(field + "_unavailable")
    coding = data["coding_agent"]
    report["runtime_status"] = _runtime_status(coding,data["runtime_id"])
    if report["runtime_status"] != "found":
        issues.append("runtime_executable_unavailable")
    secret_env = coding.get("secret_env", {}) if isinstance(coding, dict) else None
    valid_refs = isinstance(secret_env, dict) and all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in secret_env.items())
    if not valid_refs:
        issues.append("runtime_credential_references_invalid")
    extra_env = coding.get("extra_env", {}) if isinstance(coding, dict) else None
    if not isinstance(extra_env, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) or
        any(word in k.upper() for word in ("API_KEY", "ACCESS_TOKEN", "REFRESH_TOKEN",
                                           "PASSWORD", "SECRET", "PRIVATE_KEY", "CREDENTIAL"))
        for k, v in extra_env.items()
    ):
        issues.append("runtime_environment_invalid_or_sensitive")
    if report["process_identity"]["kind"] == "unavailable":
        issues.append("process_identity_unavailable")
    if probe_credentials:
        report["credential_probe"] = "not_checked"
        report["runtime_credential_probe"] = "not_checked"
        if enrolled and valid_refs:
            try:
                store = store_factory()
            except Exception:
                report["credential_probe"] = "backend_unavailable"
                issues.append("credential_backend_unavailable")
            else:
                try:
                    # Only existence is reported. Never format the value or exception.
                    if not store.get(node):
                        raise KeyError("absent")
                    report["credential_probe"] = "readable"
                except Exception:
                    report["credential_probe"] = "unavailable"
                    issues.append("node_credential_unavailable")
                try:
                    for account in secret_env.values():
                        if not store.get(account):
                            raise KeyError("absent")
                    report["runtime_credential_probe"] = "readable" if secret_env else "not_configured"
                except Exception:
                    report["runtime_credential_probe"] = "unavailable"
                    issues.append("runtime_credential_unavailable")
    report["local_checks_passed"] = not issues
    return report


def startup_evidence(node_id: str, instance_id: str, *, identity: dict | None = None) -> dict:
    """Called only after the worker has successfully resolved its credentials."""
    identity = process_identity() if identity is None else identity
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "agent_node_startup_local_evidence",
        "platform": sys.platform,
        "pid": os.getpid(),
        "process_identity": identity,
        "service_identity_policy": service_identity_status(sys.platform, identity),
        "identity_fingerprint": identity_fingerprint(node_id, instance_id),
        "credential_policy": credential_policy(sys.platform),
        "node_credential_resolution": "passed",
        "runtime_credential_resolution": "passed",
        "server_readiness": "not_checked",
    }
