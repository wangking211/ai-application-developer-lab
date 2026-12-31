"""Read-only, bounded, uncredentialed runtime discovery; never enables tasks."""
from __future__ import annotations

from dataclasses import asdict,dataclass
from typing import Iterable

from lab_app.agent.runtime_launch import resolve_launch,probe_launch,RuntimeLaunchError,PACKAGES

SUPPORTED_RUNTIMES = {key:(key,) for key in PACKAGES}


@dataclass(frozen=True)
class RuntimeDiscoveryResult:
    runtime_id: str
    available: bool
    executable: str | None
    version: str | None
    status: str
    detail: str | None = None
    launch_kind: str | None = None
    package_version: str | None = None

    def to_dict(self):
        return asdict(self)


def discover_runtime(runtime_id, *, timeout_seconds=10.0,executable=None,npm_package_root=None,node_executable=None):
    if runtime_id not in SUPPORTED_RUNTIMES:
        raise ValueError("unsupported Runtime; supported values are codex and opencode")
    if not 0<timeout_seconds<=30:
        raise ValueError("invalid probe timeout")
    try:
        launch=resolve_launch(runtime_id,executable or runtime_id,
                              npm_package_root=npm_package_root,node_executable=node_executable)
    except FileNotFoundError:
        return RuntimeDiscoveryResult(runtime_id,False,None,None,"not_found")
    except (RuntimeLaunchError,OSError,ValueError):
        return RuntimeDiscoveryResult(runtime_id,False,None,None,"unsupported_entry")
    try:
        result=probe_launch(launch,timeout_seconds=timeout_seconds)
    except (RuntimeLaunchError,OSError,ValueError):
        result={"status":"probe_error","version":None}
    return RuntimeDiscoveryResult(runtime_id,True,launch.entry,result["version"],result["status"],
        "No model request, credential validation, task authorization or sandbox verification was performed.",
        launch.kind,launch.package_version)


def discover_all(runtime_ids: Iterable[str] = ("codex","opencode")):
    return [discover_runtime(runtime_id).to_dict() for runtime_id in runtime_ids]
