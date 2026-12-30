#!/usr/bin/env python3
"""Per-instance upgrade journal and read-only recovery planner (stdlib only).

Mutating commands are internal to the elevated lifecycle scripts and require
their exclusive lifecycle lock. This tool does not control services, credentials,
server maintenance, or release cleanup. Run only from a trusted checkout.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid

INSTANCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
RELEASE = re.compile(r"[a-f0-9]{12,64}(?:-upgrade(?:\.[A-Za-z0-9]{8}|-[a-f0-9]{32}))?")
ID = re.compile(r"[a-f0-9]{32}")
PENDING = "upgrade.pending.json"
BINDINGS = ("current", "current.rollback", "current.next", "current.failed")
FORWARD = ("prepared", "stop_intent", "stopped", "switch_intent", "switched",
           "start_intent", "verified", "committed")
TERMINAL = {"committed", "rolled_back", "repair_binding_restored"}


class JournalError(Exception):
    pass


def require(condition, message="invalid journal or binding"):
    if not condition:
        raise JournalError(message)


def info(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def linked(st):
    return st is not None and (stat.S_ISLNK(st.st_mode) or
        bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)))


def directory(path):
    st = info(path)
    require(st is not None and stat.S_ISDIR(st.st_mode) and not linked(st),
            "expected real directory, not a link")
    return path


def regular(path):
    st = info(path)
    require(st is not None and stat.S_ISREG(st.st_mode) and not linked(st)
            and st.st_nlink == 1, "expected private regular file")
    return st


def sync_dir(path):
    # POSIX rename durability: flush directory metadata as well as file bytes.
    # Windows has no portable Python directory fsync. Do not claim power-loss
    # guarantees there (or for release bytes/NTFS junction rename operations).
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_atomic(path, data):
    fd, temp = tempfile.mkstemp(prefix=".upgrade-journal-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def allowed(previous, following):
    if previous in TERMINAL:
        return False
    if following == "repair_intent":
        return previous in FORWARD[:-1] or previous == "rollback_intent"
    if previous == "repair_intent":
        return following == "repair_binding_restored"
    if following == "rollback_intent":
        return previous in FORWARD[:-1]
    if previous == "rollback_intent":
        return following == "rolled_back"
    return previous in FORWARD[:-1] and FORWARD[FORWARD.index(previous)+1] == following


def valid_id(value, pattern):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


class Journal:
    def __init__(self, root, instance):
        require(valid_id(instance, INSTANCE) and not instance.endswith("."), "invalid instance")
        self.instance = instance
        self.root = directory(Path(root).absolute()).resolve(strict=True)
        self.releases = directory(self.root / "releases")
        self.home = directory(directory(self.root / "instances") / instance)
        self.pending = self.home / PENDING

    def release(self, name):
        require(valid_id(name, RELEASE), "invalid release ID")
        p = directory(self.releases / name)
        regular(p / ".install-complete")
        return p

    def binding(self, name):
        p = self.home / name
        st = info(p)
        if st is None:
            return None
        if os.name == "nt":
            require(getattr(st, "st_reparse_tag", None) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
                    "expected NTFS junction")
        else:
            require(stat.S_ISLNK(st.st_mode), "expected symlink")
        target = p.resolve(strict=True)
        require(target.parent == self.releases, "binding outside release root")
        require(target == self.release(target.name), "invalid release target")
        return target.name

    def bindings(self):
        return {name: self.binding(name) for name in BINDINGS}

    def load(self, path=None):
        path = self.pending if path is None else path
        require(regular(path).st_size <= 16384, "journal exceeds size limit")
        with path.open(encoding="utf-8") as stream:
            d = json.load(stream)
        require(isinstance(d, dict) and set(d) == {
            "schema_version", "transaction_id", "instance", "old_release",
            "candidate_release", "was_running", "maintenance_id", "phase", "events",
        })
        require(type(d["schema_version"]) is int and d["schema_version"] == 1)
        require(d["instance"] == self.instance and valid_id(d["transaction_id"], ID))
        require(valid_id(d["old_release"], RELEASE) and valid_id(d["candidate_release"], RELEASE)
                and d["old_release"] != d["candidate_release"])
        require(type(d["was_running"]) is bool)
        require(d["maintenance_id"] is None or valid_id(d["maintenance_id"], ID))
        require(not d["was_running"] or d["maintenance_id"] is not None)
        events = d["events"]
        require(isinstance(events, list) and 1 <= len(events) <= 10)
        previous = None
        for event in events:
            require(isinstance(event, dict) and set(event) == {"phase", "at"})
            phase, at = event["phase"], event["at"]
            require(isinstance(phase, str) and isinstance(at, str) and len(at) <= 40)
            require(dt.datetime.fromisoformat(at).tzinfo is not None)
            require(phase == "prepared" if previous is None else allowed(previous, phase))
            previous = phase
        require(d["phase"] == previous)
        return d

    def begin(self, candidate, was_running, maintenance_id):
        require(info(self.pending) is None, "pending journal; inspect before retrying")
        require(type(was_running) is bool)
        require(maintenance_id is None or valid_id(maintenance_id, ID))
        require(not was_running or maintenance_id is not None, "running service needs maintenance generation")
        self.release(candidate)
        bindings = self.bindings()
        old = bindings["current"]
        require(old is not None and old != candidate and all(bindings[k] is None for k in BINDINGS[1:]),
                "invalid current or residual recovery bindings")
        d = {"schema_version": 1, "transaction_id": uuid.uuid4().hex,
             "instance": self.instance, "old_release": old, "candidate_release": candidate,
             "was_running": was_running, "maintenance_id": maintenance_id,
             "phase": "prepared", "events": [{"phase": "prepared", "at": now()}]}
        write_atomic(self.pending, d)
        return d["transaction_id"]

    def stage(self, transaction_id, phase):
        d = self.load()
        require(d["transaction_id"] == transaction_id, "transaction mismatch")
        require(allowed(d["phase"], phase), "invalid phase transition")
        if phase in ("switched", "verified", "committed", "rolled_back", "repair_binding_restored"):
            expected = d["old_release"] if phase in ("rolled_back", "repair_binding_restored") else d["candidate_release"]
            require(self.binding("current") == expected, "current binding does not match journal")
        d["phase"] = phase
        d["events"].append({"phase": phase, "at": now()})
        write_atomic(self.pending, d)

    def archive(self, transaction_id):
        d = self.load()
        require(d["transaction_id"] == transaction_id and d["phase"] in TERMINAL)
        b = self.bindings()
        expected = d["candidate_release"] if d["phase"] == "committed" else d["old_release"]
        require(b["current"] == expected and b["current.rollback"] is None
                and b["current.next"] is None and (b["current.failed"] is None or
                    (d["phase"] == "rolled_back" and b["current.failed"] == d["candidate_release"])),
                "unexpected recovery bindings during archive")
        history = self.home / "upgrade-history"
        history.mkdir(exist_ok=True)
        directory(history)
        destination = history / (transaction_id + ".json")
        require(info(destination) is None, "history record already exists")
        os.replace(self.pending, destination)
        sync_dir(history)
        sync_dir(self.home)

    def repair_plan(self):
        """Snapshot only, never proof of stopped process or permission to apply."""
        result = {"schema_version": 1, "instance": self.instance, "read_only": True,
                  "service_state": "not_checked", "server_maintenance": "not_checked",
                  "automatic_apply": False}
        if info(self.pending) is None:
            # Legacy recovery evidence is never interpreted without a journal.
            result["decision"] = ("legacy_artifacts_manual_review" if
                                  any(info(self.home / n) is not None for n in BINDINGS[1:]) else "no_pending_journal")
            return result
        d = self.load()
        self.release(d["old_release"])
        self.release(d["candidate_release"])
        b = self.bindings()
        old, new = d["old_release"], d["candidate_release"]
        result.update(journal=d, bindings=b)
        consistent = (b["current"] in (None, old, new) and
                      b["current.rollback"] in (None, old) and
                      b["current.next"] in (None, new) and
                      b["current.failed"] in (None, new))
        if not consistent:
            decision = "binding_mismatch_manual_review"
        elif d["phase"] in TERMINAL:
            expected = new if d["phase"] == "committed" else old
            decision = ("terminal_cleanup_review" if b["current"] == expected else "binding_mismatch_manual_review")
        elif b["current"] == old:
            decision = "verify_old_service_and_review_cleanup"
        elif b["current.rollback"] == old and b["current"] in (None, new):
            decision = "rollback_candidate_after_verified_stop"
        else:
            decision = "ambiguous_manual_review"
        result["decision"] = decision
        return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--instance", required=True)
    sub = p.add_subparsers(dest="command", required=True)
    begin = sub.add_parser("begin")
    begin.add_argument("--candidate", required=True)
    begin.add_argument("--was-running", required=True, choices=("0", "1"))
    begin.add_argument("--maintenance-id")
    stage = sub.add_parser("stage")
    stage.add_argument("transaction_id")
    stage.add_argument("phase", choices=FORWARD[1:] + ("rollback_intent", "rolled_back"))
    archive = sub.add_parser("archive")
    archive.add_argument("transaction_id")
    sub.add_parser("repair")
    args = p.parse_args(argv)
    try:
        j = Journal(args.root, args.instance)
        if args.command == "begin":
            print(j.begin(args.candidate, args.was_running == "1", args.maintenance_id or None))
        elif args.command == "stage":
            j.stage(args.transaction_id, args.phase)
        elif args.command == "archive":
            j.archive(args.transaction_id)
        else:
            report = j.repair_plan()
            print(json.dumps(report, indent=2))
            return 0 if report["decision"] == "no_pending_journal" else 2
        return 0
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, JournalError):
        # Never echo arbitrary paths, journal content or OS errors.
        print(json.dumps({"error": "journal_or_binding_invalid_or_unavailable",
                          "automatic_apply": False}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
