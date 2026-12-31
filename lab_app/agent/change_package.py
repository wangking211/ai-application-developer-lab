"""Bounded, content-addressed Git worktree deltas; no commit or remote push."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from lab_app.agent.workspace import WorkspaceManager, require_commit_sha

MAX_FILES = 64
MAX_FILE_BYTES = 256 * 1024
MAX_RAW_BYTES = 512 * 1024
MAX_PACKAGE_BYTES = 1024 * 1024
SCOPE = ("tenant_id", "project_id", "run_id", "repository_id", "base_commit")
IDENTITY = SCOPE + ("task_id", "node_id", "instance_id", "workspace_id", "execution_id", "fencing_token")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
            *(f"lpt{i}" for i in range(1, 10))}


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _path(value):
    if not isinstance(value, str) or len(value) > 512 or any(
            ord(c) < 32 or ord(c) == 127 or c in '\\:*?"<>|' for c in value):
        raise ValueError("invalid change path")
    for part in value.split("/"):
        if (not part or part in (".", "..") or part != part.rstrip(" .")
                or part != part.lstrip() or part.casefold().split(".")[0] in RESERVED
                or "~" in part or part.casefold().endswith((".pem", ".key", ".p12", ".pfx"))):
            raise ValueError("unsafe portable change path")
    WorkspaceManager._relative_path(value)
    return value


def _overlap(a, b):
    a, b = a.casefold(), b.casefold()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _image(data, mode):
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("change file exceeds size limit")
    return {"mode": mode, "sha256": _hash(data), "data": base64.b64encode(data).decode("ascii")}


def _decode(image):
    if image is None:
        return None
    if (not isinstance(image, dict) or set(image) != {"mode", "sha256", "data"}
            or image["mode"] not in ("100644", "100755")
            or not isinstance(image["data"], str)
            or len(image["data"]) > 4 * ((MAX_FILE_BYTES + 2) // 3)):
        raise ValueError("invalid change image")
    data = base64.b64decode(image["data"], validate=True)
    if len(data) > MAX_FILE_BYTES or _image(data, image["mode"]) != image:
        raise ValueError("change image hash or encoding mismatch")
    return data


def validate_package(package, *, expected=None):
    """Validate exact schema and return the canonical content ID."""
    if not isinstance(package, dict) or set(package) != {"schema_version", "identity", "changes", "package_id"}:
        raise ValueError("invalid change package")
    if type(package["schema_version"]) is not int or package["schema_version"] != 1:
        raise ValueError("unsupported change package version")
    identity = package["identity"]
    if not isinstance(identity, dict) or set(identity) != set(IDENTITY):
        raise ValueError("invalid change identity")
    for key in IDENTITY:
        value = identity[key]
        if key == "fencing_token":
            if type(value) is not int or value < 1 or value > 2**63 - 1:
                raise ValueError("invalid fencing token")
        elif not isinstance(value, str) or not value.strip() or len(value) > 256 or any(ord(c)<32 for c in value):
            raise ValueError("invalid change identity field")
    require_commit_sha(identity["base_commit"])
    if not re.fullmatch(r"[a-f0-9]{32}", identity["execution_id"]):
        raise ValueError("invalid execution identity")
    if expected is not None and any(identity.get(k) != v for k, v in expected.items()):
        raise PermissionError("change package provenance mismatch")
    changes = package["changes"]
    if not isinstance(changes, list) or len(changes) > MAX_FILES:
        raise ValueError("invalid change count")
    paths, size = [], 0
    for entry in changes:
        if not isinstance(entry, dict) or set(entry) != {"path", "before", "after"}:
            raise ValueError("invalid change entry")
        path = _path(entry["path"])
        if any(_overlap(path, other) for other in paths):
            raise ValueError("overlapping change paths")
        paths.append(path)
        for image in (entry["before"], entry["after"]):
            data = _decode(image)
            size += len(data) if data is not None else 0
        if entry["before"] == entry["after"]:
            raise ValueError("change entry is unchanged")
    if paths != sorted(paths) or size > MAX_RAW_BYTES:
        raise ValueError("change order or byte budget violated")
    body = _canonical({k: v for k, v in package.items() if k != "package_id"})
    if len(body) > MAX_PACKAGE_BYTES or _hash(body) != package["package_id"]:
        raise ValueError("change package digest mismatch")
    return package["package_id"]


def _git(root, *args):
    # Bound output on disk, avoid shell, external diffs and filesystem monitors.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.filemode=true",
                                 "--literal-pathspecs", "-C", str(root), *args],
                                stdout=output, stderr=subprocess.DEVNULL, timeout=20)
        if result.returncode:
            raise ValueError("Git change inspection failed")
        output.seek(0, 2)
        if output.tell() > MAX_PACKAGE_BYTES:
            raise ValueError("Git change inspection exceeds limit")
        output.seek(0)
        return output.read()


def _paths(root, *args):
    return [part.decode("utf-8", errors="strict") for part in _git(root, *args).split(b"\0") if part]


def _physical(root, path):
    current = root
    parts = _path(path).split("/")
    for i, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return root.joinpath(*parts), None
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("symlink or reparse point is not transportable")
        if i < len(parts)-1 and not stat.S_ISDIR(info.st_mode):
            raise ValueError("non-directory path ancestor")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("only ordinary single-link files can be transported")
    return current, info


def _worktree_image(root, path, *, mode_hint=None):
    file, info = _physical(root, path)
    if info is None:
        return None
    if info.st_size > MAX_FILE_BYTES:
        raise ValueError("change file exceeds size limit")
    with file.open("rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    mode = mode_hint if os.name == "nt" and mode_hint else "100755" if info.st_mode & stat.S_IXUSR else "100644"
    return _image(data, mode)


def _base_image(root, base, path):
    entries = _git(root, "ls-tree", "-z", base, "--", path).split(b"\0")
    if entries == [b""]:
        return None
    if len(entries) != 2:
        raise ValueError("ambiguous base path")
    header, name = entries[0].split(b"\t", 1)
    mode, kind, oid = header.decode("ascii").split(" ")
    if name.decode("utf-8") != path or kind != "blob" or mode not in ("100644", "100755"):
        raise ValueError("non-regular base path")
    if int(_git(root, "cat-file", "-s", oid)) > MAX_FILE_BYTES:
        raise ValueError("base file exceeds size limit")
    return _image(_git(root, "cat-file", "blob", oid), mode)


def _verified_root(manager, identity):
    manager.verify_workspace_baseline(identity["workspace_id"], tenant_id=identity["tenant_id"],
        project_id=identity["project_id"], repository_id=identity["repository_id"],
        expected_base_commit=identity["base_commit"])
    return Path(manager._workspace(identity["workspace_id"], identity["tenant_id"]).worktree_path).resolve(strict=True)


def capture_change_package(manager, *, identity):
    """Call only after process-scope termination, on a quiescent trusted workspace."""
    if os.name == "nt":
        raise ValueError("change capture requires a POSIX worktree")
    identity = dict(identity)
    root = _verified_root(manager, identity)
    base = identity["base_commit"]
    if _git(root, "ls-files", "--unmerged", "-z"):
        raise ValueError("unmerged index")
    if any(entry[:1] == "S" or entry[:1].islower() for entry in _paths(root, "ls-files", "-v", "-z")):
        raise ValueError("hidden index entries are unsupported")
    candidates = set(_paths(root, "diff", "--name-only", "-z", "--no-renames",
                            "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", base, "--"))
    candidates.update(_paths(root, "diff", "--cached", "--name-only", "-z", "--no-renames", base, "--"))
    candidates.update(_paths(root, "ls-files", "--others", "--exclude-standard", "-z"))
    if len(candidates) > MAX_FILES:
        raise ValueError("too many changed files")
    changes = []
    size = 0
    for path in sorted(candidates):
        _path(path)
        before = _base_image(root, base, path)
        after = _worktree_image(root, path, mode_hint=before["mode"] if before else "100644")
        if before != after:
            changes.append({"path": path, "before": before, "after": after})
            size += sum(len(_decode(image)) for image in (before, after) if image is not None)
            if size > MAX_RAW_BYTES:
                raise ValueError("change byte budget exceeded")
    _verified_root(manager, identity)
    body = {"schema_version": 1, "identity": identity, "changes": changes}
    package = {**body, "package_id": _hash(_canonical(body))}
    validate_package(package)
    return package


def integrate_packages(manager, *, scope, packages, task_id):
    """Trusted operator/service only. No implicit merge, commit, push or test."""
    if os.name == "nt":
        raise ValueError("change integration requires a POSIX worktree")
    if set(scope) != set(SCOPE) or not 1 <= len(packages) <= 64:
        raise ValueError("explicit run scope and bounded packages are required")
    package_ids, task_ids, entries, conflicts = [], set(), [], []
    if sum(len(p.get("changes", [])) for p in packages if isinstance(p, dict) and isinstance(p.get("changes"), list)) > 256:
        raise ValueError("integration file budget exceeded")
    for package in packages:
        package_id = validate_package(package, expected=scope)
        source_task = package["identity"]["task_id"]
        if source_task in task_ids or package_id in package_ids:
            raise ValueError("duplicate source task/package")
        task_ids.add(source_task)
        package_ids.append(package_id)
        for entry in package["changes"]:
            for previous, previous_id in entries:
                if _overlap(entry["path"], previous["path"]):
                    conflicts.append({"paths": [previous["path"], entry["path"]],
                                      "packages": [previous_id, package_id]})
            entries.append((entry, package_id))
    if conflicts:
        return {"status": "conflict", "conflicts": conflicts, "package_ids": package_ids}
    ws = manager.create_worktree(repository_id=scope["repository_id"], tenant_id=scope["tenant_id"],
        project_id=scope["project_id"], task_id=task_id, base_ref=scope["base_commit"],
        expected_base_commit=scope["base_commit"])
    identity = {**scope, "workspace_id": ws["workspace_id"]}
    try:
        root = _verified_root(manager, identity)
        for entry, _ in entries:
            # Verify both immutable Git object and actual fresh checkout, including mode.
            if (_base_image(root, scope["base_commit"], entry["path"]) != entry["before"]
                    or _worktree_image(root, entry["path"], mode_hint=entry["before"]["mode"]
                                       if entry["before"] else None) != entry["before"]):
                raise ValueError("integration base image differs")
        for entry, _ in entries:
            path, info = _physical(root, entry["path"])
            after = entry["after"]
            if after is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("wb" if info else "xb") as f:
                    f.write(_decode(after))
                if os.name != "nt":
                    path.chmod(0o755 if after["mode"] == "100755" else 0o644)
                elif after["mode"] != (entry["before"]["mode"] if entry["before"] else "100644"):
                    raise ValueError("executable mode changes unsupported on Windows")
        for entry, _ in entries:
            after = entry["after"]
            if _worktree_image(root, entry["path"], mode_hint=after["mode"] if after else None) != after:
                raise ValueError("integration postcondition failed")
        _verified_root(manager, identity)
    except Exception:
        manager.remove_worktree(workspace_id=ws["workspace_id"], tenant_id=scope["tenant_id"])
        raise
    return {"status": "ready_for_test", "workspace": ws, "package_ids": package_ids}
