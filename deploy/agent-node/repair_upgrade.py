#!/usr/bin/env python3
"""Explicit, offline binding repair for interrupted Windows/macOS upgrades.

No stop/start/enable/resume, credential access, state-db writes, or release
deletion. The operator must stop and disable the selected service independently,
verify the process tree and the server's matching maintenance/drain generation,
and keep it fenced throughout repair. Service-manager checks are repeated under
the same lifecycle lock as install/upgrade/uninstall.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

from upgrade_journal import (
    Journal, JournalError, ID, TERMINAL, directory, info, regular, require,
    sync_dir, valid_id,
)

MAC_ROOT = Path("/opt/mindos-agent")
MAC_LOCK = Path("/var/run/mindos-agent-node-lifecycle.lock")
MAC_PLISTS = Path("/Library/LaunchDaemons")


@contextmanager
def windows_lock(path):
    """Win32 share mode 0 is compatible with PowerShell FileShare.None."""
    from ctypes import wintypes
    if info(path) is not None:
        regular(path)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                          wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                          wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # GENERIC_READ|WRITE, no sharing, OPEN_ALWAYS, OPEN_REPARSE_POINT.
    handle = open_file(str(path), 0xC0000000, 0, None, 4, 0x00200080, None)
    require(handle not in (None, ctypes.c_void_p(-1).value), "lifecycle lock unavailable")
    try:
        yield
    finally:
        close(handle)


@contextmanager
def mac_lock(path):
    # No age/PID-based stale lock removal. A SIGKILL can leave this directory.
    path.mkdir(mode=0o700)
    try:
        yield
    finally:
        path.rmdir()


def run_query(args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, errors="replace",
                            timeout=20, **kwargs)
    return result.returncode, result.stdout, result.stderr


def mac_disabled_and_unloaded(journal, *, query=run_query, plist_dir=MAC_PLISTS):
    # launchctl print is diagnostic output, not a stable machine API.
    # Unknown format, missing registration, query failure: decline repair.
    label = "com.mizhike.mindos-agent-node." + journal.instance
    plist = plist_dir / (label + ".plist")
    st = regular(plist)
    require(st.st_uid == 0 and not st.st_mode & 0o022, "untrusted LaunchDaemon plist")
    with plist.open("rb") as stream:
        doc = plistlib.load(stream)
    current = journal.home / "current"
    require(doc.get("Label") == label and doc.get("WorkingDirectory") == str(current)
            and (doc.get("ProgramArguments") or [None])[0] == str(current / "venv/bin/python"),
            "LaunchDaemon registration mismatch")
    code, out, _ = query(["/bin/launchctl", "print-disabled", "system"])
    pattern = r'^\s*"' + re.escape(label) + r'"\s*=>\s*(?:disabled|true)\s*$'
    # Some macOS versions display disabled instead of true. Require exactly
    # one matching label, and never infer disabled from absence.
    entries = [line for line in out.splitlines() if re.match(
        r'^\s*"' + re.escape(label) + r'"\s*=>', line)]
    require(code == 0 and len(entries) == 1 and re.fullmatch(pattern, entries[0]),
            "LaunchDaemon is not positively disabled")
    code, _, _ = query(["/bin/launchctl", "print", "system"])
    require(code == 0, "system launchd domain unavailable")
    code, _, err = query(["/bin/launchctl", "print", "system/" + label])
    require(code == 113 and re.search(
        r'Could not find service "' + re.escape(label) + r'" in domain for system(?:\s|$)', err),
        "LaunchDaemon absence not established")
    return True


WINDOWS_PROBE = r"""
$ErrorActionPreference='Stop'
$name=$env:MINDOS_REPAIR_SERVICE
$exe=$env:MINDOS_REPAIR_EXE
$svc=Get-CimInstance -ClassName Win32_Service -Filter "Name='$name'"
if(@($svc).Count -ne 1 -or !$svc){exit 2}
$scm=Get-Service -Name $name -ErrorAction Stop
if($svc.State -ne 'Stopped' -or $svc.StartMode -ne 'Disabled' -or
   $svc.ProcessId -ne 0 -or $scm.Status -ne 'Stopped' -or
   $scm.StartType -ne 'Disabled' -or
   ([string]$svc.PathName).Trim('"') -ine $exe){exit 2}
# Check the intended wrapper registration as well as SCM state.
$item=Get-Item -LiteralPath $exe -Force
if($item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint){exit 2}
$xml=[IO.Path]::ChangeExtension($exe,'.xml')
$item=Get-Item -LiteralPath $xml -Force
if($item.PSIsContainer -or $item.Attributes -band [IO.FileAttributes]::ReparsePoint){exit 2}
$settings=[Xml.XmlReaderSettings]::new()
$settings.DtdProcessing=[Xml.DtdProcessing]::Prohibit
$settings.XmlResolver=$null
$reader=[Xml.XmlReader]::Create($xml,$settings)
try{$doc=[Xml.XmlDocument]::new();$doc.XmlResolver=$null;$doc.Load($reader)}finally{$reader.Dispose()}
if($doc.service.id -ne $name -or
   $doc.service.workingdirectory -ine $env:MINDOS_REPAIR_CURRENT -or
   $doc.service.executable -ine (Join-Path $env:MINDOS_REPAIR_CURRENT 'venv\Scripts\python.exe')){exit 2}
exit 0
"""


def windows_disabled_and_stopped(journal, *, query=run_query):
    directory(journal.root / "service")
    name = "MindOSAgentNode-" + journal.instance
    env = dict(os.environ, MINDOS_REPAIR_SERVICE=name,
               MINDOS_REPAIR_EXE=str(journal.root / "service" / (name + ".exe")),
               MINDOS_REPAIR_CURRENT=str(journal.home / "current"))
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    code, _, _ = query([str(exe), "-NoProfile", "-NonInteractive", "-Command", WINDOWS_PROBE], env=env)
    require(code == 0, "SCM registration or stopped/disabled checks failed")
    return True


def checked_bindings(j, d):
    b = j.bindings()
    old, new = d["old_release"], d["candidate_release"]
    require(b["current"] in (None, old, new) and
            b["current.rollback"] in (None, old) and
            b["current.next"] in (None, new) and
            b["current.failed"] in (None, new), "unrelated recovery binding")
    require(b["current.next"] is None or b["current.failed"] is None,
            "ambiguous duplicate recovery bindings")
    if d["phase"] in ("prepared", "stop_intent", "stopped"):
        require(b["current"] == old and b["current.failed"] is None,
                "binding changed before durable switch intent")
    if d["phase"] in TERMINAL:
        expected = new if d["phase"] == "committed" else old
        require(b["current"] == expected, "terminal binding mismatch")
        if d["phase"] == "committed":
            require(b["current.failed"] is None and b["current.next"] is None,
                    "unexpected committed recovery artifacts")
    else:
        require(b["current"] == old or b["current.rollback"] == old,
                "missing validated old binding; manual review required")
        if b["current"] == new:
            require(b["current.failed"] is None and b["current.next"] is None,
                    "ambiguous duplicate candidate bindings")
    return b


def authorize(d, transaction_id, maintenance_id):
    require(d["transaction_id"] == transaction_id, "transaction mismatch")
    require(d["maintenance_id"] == maintenance_id, "maintenance generation mismatch")


def remove_binding(j, name, expected):
    require(j.binding(name) == expected, "binding changed during repair")
    path = j.home / name
    # rmdir on a verified junction removes only the junction; never recurse.
    if os.name == "nt":
        path.rmdir()
    else:
        path.unlink()
    sync_dir(j.home)


def move_binding(j, source, target, expected):
    require(j.binding(source) == expected and j.binding(target) is None,
            "binding changed during repair")
    (j.home / source).rename(j.home / target)
    sync_dir(j.home)


def repair_locked(j, transaction_id, maintenance_id, stopped_probe):
    """Internal engine; caller MUST hold platform lifecycle lock and attest quiescence.

    Recheck the service manager before every durable change. If unavailable,
    abort and leave the journal/recovery binding for a later retry.
    """
    require(valid_id(transaction_id, ID), "invalid transaction ID")
    def fence():
        require(stopped_probe(j) is True, "service not proven disabled and stopped")

    if info(j.pending) is None:
        # Retry or explicit cleanup of a known archived failed candidate.
        # Never guess a legacy transaction from orphaned links, or accept a
        # superseded release.
        path = directory(j.home / "upgrade-history") / (transaction_id + ".json")
        d = j.load(path)
        authorize(d, transaction_id, maintenance_id)
        require(d["phase"] in TERMINAL, "archived record is not terminal")
        b = checked_bindings(j, d)
        require(b["current.rollback"] is None and b["current.next"] is None,
                "archived transaction has unexpected recovery artifacts")
        # A normal Windows rollback archives its journal but deliberately
        # leaves current.failed. Exact archived rolled_back + candidate match
        # plus operator confirmation is sufficient to remove only that link.
        failed = b["current.failed"] is not None
        require(not failed or d["phase"] == "rolled_back",
                "unexpected archived failed binding")
        fence()
        if failed:
            remove_binding(j, "current.failed", d["candidate_release"])
        return {"transaction_id": transaction_id, "instance": j.instance,
                "phase": d["phase"], "current_release": b["current"], "already_archived": True,
                "cleaned_archived_failure": failed}

    d = j.load()
    authorize(d, transaction_id, maintenance_id)
    j.release(d["old_release"])
    j.release(d["candidate_release"])
    b = checked_bindings(j, d)
    fence()
    if d["phase"] not in TERMINAL:
        if d["phase"] != "repair_intent":
            j.stage(transaction_id, "repair_intent")
        old, new = d["old_release"], d["candidate_release"]
        # Candidate is moved aside, not overwritten. An interruption between
        # these renames is recognized by old rollback + missing current.
        if b["current"] == new:
            fence()
            move_binding(j, "current", "current.failed", new)
        if j.binding("current") is None:
            fence()
            move_binding(j, "current.rollback", "current", old)
        fence()
        j.stage(transaction_id, "repair_binding_restored")
        d = j.load()

    # Terminal record is durable before any evidence cleanup. Only validated
    # links owned by this transaction are removed; both releases are retained.
    b = checked_bindings(j, d)
    for name in ("current.rollback", "current.next", "current.failed"):
        if b[name] is not None:
            fence()
            remove_binding(j, name, b[name])
    fence()
    j.archive(transaction_id)
    return {"transaction_id": transaction_id, "instance": j.instance,
            "phase": d["phase"], "current_release": j.binding("current"), "already_archived": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--transaction-id", required=True)
    parser.add_argument("--maintenance-id")
    parser.add_argument("--confirm-quiesced", action="store_true",
                        help="Attest all workers/children stopped and exact server maintenance verified")
    args = parser.parse_args(argv)
    try:
        require(args.confirm_quiesced, "explicit operator confirmation required")
        j = Journal(args.root, args.instance)
        if os.name == "nt":
            require(bool(ctypes.windll.shell32.IsUserAnAdmin()), "elevated administrator required")
            lock = windows_lock(j.root / "lifecycle.lock")
            probe = windows_disabled_and_stopped
        elif sys.platform == "darwin":
            require(os.geteuid() == 0 and j.root == MAC_ROOT.resolve(strict=True),
                    "macOS root and default install root required")
            lock = mac_lock(MAC_LOCK)
            probe = mac_disabled_and_unloaded
        else:
            raise JournalError("unsupported platform")
        with lock:
            result = repair_locked(j, args.transaction_id, args.maintenance_id, probe)
        result.update(service_started_by_repair=False, service_enabled_by_repair=False, server_resumed=False,
                      operator_quiescence_attested=True)
        print(json.dumps(result, indent=2))
        return 0
    except (JournalError, OSError, RuntimeError, ValueError, TypeError, KeyError,
            subprocess.SubprocessError):
        # Only known local error classes are emitted; no paths/credentials/logs.
        print(json.dumps({"error": "repair_refused_or_interrupted",
                          "service_started": False, "server_resumed": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
