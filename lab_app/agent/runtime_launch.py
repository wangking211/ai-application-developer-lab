"""Trusted local runtime entry resolution without executing command wrappers.

An administrator controls the installation and PATH. A resolved entry/hash is
local drift evidence, not a signature, dependency integrity proof or sandbox.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from lab_app.agent.process_scope import spawn_scope, execute_scope

PACKAGES = {"codex":("@openai/codex",), "opencode":("opencode-ai","@opencode/cli")}
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
_VERSION = re.compile(VERSION)
_WRAPPERS = {".cmd",".bat",".ps1"}


class RuntimeLaunchError(RuntimeError):
    """Redacted local runtime resolution or verification error."""


@dataclass(frozen=True)
class RuntimeLaunch:
    runtime_id: str
    argv_prefix: tuple[str,...]
    kind: str
    entry: str
    manifest: str | None = None
    package_version: str | None = None

    def fingerprint(self):
        """Hash the directly invoked interpreter/entry and npm manifest."""
        digest=hashlib.sha256()
        for path in dict.fromkeys((*self.argv_prefix,self.entry,*([self.manifest] if self.manifest else []))):
            # Prefix consists only of executable plus optional script, never flags.
            p=Path(path)
            before=p.stat()
            digest.update(str(p).encode("utf-8"))
            with p.open("rb") as f:
                for block in iter(lambda:f.read(1024*1024),b""):
                    digest.update(block)
            after=p.stat()
            if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
                raise RuntimeLaunchError("runtime entry changed while hashing")
        return digest.hexdigest()


def _file(path):
    try:
        original=Path(path).expanduser()
        resolved=original.resolve(strict=True)
        if not resolved.is_file():
            raise RuntimeLaunchError("runtime entry is not a regular file")
        return resolved
    except (OSError,ValueError) as exc:
        raise RuntimeLaunchError("runtime entry cannot be resolved") from exc


def _executable(value):
    if not isinstance(value,str) or not value.strip():
        raise RuntimeLaunchError("runtime executable must be configured")
    found=shutil.which(os.path.expanduser(value))
    if not found:
        raise FileNotFoundError("configured runtime executable not found")
    # Preserve the original wrapper path for package-root resolution.
    return Path(found).absolute()


def _native(path):
    if path.suffix.lower() in _WRAPPERS:
        raise RuntimeLaunchError("shell wrappers are not native runtime entrances")
    if os.name=="nt" and path.suffix.lower()!=".exe":
        raise RuntimeLaunchError("Windows runtime requires a native EXE or verified npm entry")
    if os.name!="nt" and not os.access(path,os.X_OK):
        raise RuntimeLaunchError("runtime entry is not executable")
    return str(path)


def _is_node_script(path):
    if path.suffix.lower() in (".js",".mjs",".cjs"):
        return True
    with path.open("rb") as f:
        line=f.read(256).split(b"\n",1)[0].rstrip(b"\r")
    return line in (b"#!/usr/bin/env node",b"#!/usr/bin/node",b"#!/usr/local/bin/node")


def _npm_launch(runtime_id, root, node_executable):
    try:
        root=Path(root).expanduser().resolve(strict=True)
        manifest=_file(root/"package.json")
        if manifest.parent!=root or manifest.stat().st_size>256*1024:
            raise RuntimeLaunchError("invalid npm package manifest")
        raw=json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(raw,dict) or raw.get("name") not in PACKAGES.get(runtime_id,()):
            raise RuntimeLaunchError("npm package name is not allowed for this runtime")
        version=raw.get("version")
        if not isinstance(version,str) or not _VERSION.fullmatch(version):
            raise RuntimeLaunchError("invalid npm package version")
        bin_map=raw.get("bin")
        relative=bin_map.get(runtime_id) if isinstance(bin_map,dict) else bin_map
        if not isinstance(relative,str) or not relative or Path(relative).is_absolute():
            raise RuntimeLaunchError("npm manifest lacks the expected command entry")
        entry=_file(root/relative)
        if not entry.is_relative_to(root):
            raise RuntimeLaunchError("npm entry escapes the configured package root")
        if _is_node_script(entry):
            node=_file(_executable(node_executable or "node"))
            # Do not let the administrator accidentally configure an npm
            # wrapper as the Node interpreter, even on POSIX.
            if node.name.lower() not in ("node","node.exe","nodejs"):
                raise RuntimeLaunchError("Node interpreter must be a native Node executable")
            prefix=(_native(node),str(entry))
            kind="npm_node"
        else:
            prefix=(_native(entry),)
            kind="npm_native"
        return RuntimeLaunch(runtime_id,prefix,kind,str(entry),str(manifest),version)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise RuntimeLaunchError("cannot validate npm entry manifest") from exc


def resolve_launch(runtime_id, executable, *, npm_package_root=None,node_executable=None):
    if npm_package_root is not None:
        if runtime_id not in PACKAGES:
            raise RuntimeLaunchError("npm resolution supported only for Codex and OpenCode")
        return _npm_launch(runtime_id,npm_package_root,node_executable)
    original=_executable(executable)
    resolved=_file(original)
    # On Windows a standard npm .cmd shim is never executed or parsed.
    # Its location is used solely to find allowlisted package manifests.
    if original.suffix.lower() in _WRAPPERS or resolved.suffix.lower() in _WRAPPERS:
        if original.suffix.lower()!=".cmd" or original.stem.lower()!=runtime_id or runtime_id not in PACKAGES:
            raise RuntimeLaunchError("unsupported shell wrapper; configure a trusted native/npm entry")
        roots=[original.parent/"node_modules"]
        if original.parent.name.lower()==".bin":
            roots.append(original.parent.parent)
        candidates=[]
        for root in roots:
            for package in PACKAGES[runtime_id]:
                candidate=root/Path(package)
                if (candidate/"package.json").is_file():
                    candidates.append(candidate.resolve())
        candidates=list(dict.fromkeys(candidates))
        if len(candidates)!=1:
            raise RuntimeLaunchError("npm wrapper package root missing or ambiguous")
        return _npm_launch(runtime_id,candidates[0],node_executable)
    # POSIX npm symlink often points at package/bin/codex.js or bin/opencode.
    # Only use a manifest when the discovered entry is exactly its declared bin.
    if runtime_id in PACKAGES:
        for root in (resolved.parent,resolved.parent.parent):
            if (root/"package.json").is_file():
                try:
                    launch=_npm_launch(runtime_id,root,node_executable)
                except RuntimeLaunchError:
                    continue
                if Path(launch.entry)==resolved:
                    return launch
    return RuntimeLaunch(runtime_id,(_native(resolved),),"native" if os.name=="nt" else "posix_direct",str(resolved))


def normalize_version(runtime_id, value):
    if not isinstance(value,str):
        return None
    prefixes={"codex":r"(?:codex(?:-cli)?\s+)?","opencode":r"(?:opencode(?:-cli)?\s+)?"}
    prefix=prefixes.get(runtime_id,"")
    match=re.fullmatch(prefix+r"v?("+VERSION+r")",value.strip(),flags=re.IGNORECASE)
    return match.group(1) if match else None


def probe_launch(launch, *, timeout_seconds=10):
    """Bounded version-only probe; no inherited secrets or user config."""
    if not 0<timeout_seconds<=30:
        raise ValueError("invalid runtime probe timeout")
    with tempfile.TemporaryDirectory(prefix="lab005-runtime-probe-") as home:
        env={"PATH":os.environ.get("PATH",os.defpath),"HOME":home,"USERPROFILE":home,
             "APPDATA":home,"LOCALAPPDATA":home,"TMP":home,"TEMP":home,"TMPDIR":home,
             "XDG_CONFIG_HOME":home,"XDG_DATA_HOME":home,"XDG_CACHE_HOME":home,
             "XDG_STATE_HOME":home,"CODEX_HOME":home,"NO_COLOR":"1","GIT_TERMINAL_PROMPT":"0",
             "OPENCODE_DISABLE_AUTOUPDATE":"true","OPENCODE_DISABLE_TELEMETRY":"true"}
        result=execute_scope(spawn_scope([*launch.argv_prefix,"--version"],cwd=home,env=env,merge_stderr=False),
            kind="runtime_probe",timeout=timeout_seconds,max_output=8192,success_status="succeeded",
            cancelled=lambda:False)
    if result["status"]!="succeeded":
        status="probe_timeout" if result["status"]=="timed_out" else "probe_"+result["status"]
        return {"status":status,"version":None}
    version=normalize_version(launch.runtime_id,result["output"])
    if version is None:
        return {"status":"version_unrecognized","version":None}
    if launch.package_version and launch.package_version!=version:
        return {"status":"package_version_mismatch","version":version}
    return {"status":"detected","version":version}


def verify_launch(launch,expected_version):
    expected=normalize_version(launch.runtime_id,expected_version)
    if expected is None:
        raise RuntimeLaunchError("configure the exact observed runtime version")
    result=probe_launch(launch)
    if result["status"]!="detected" or result["version"]!=expected:
        raise RuntimeLaunchError("configured runtime version does not match a clean scoped probe")
    return result["version"]
