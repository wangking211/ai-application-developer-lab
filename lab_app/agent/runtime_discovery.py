"""LAB-005I-05: discover installed coding runtimes without auto-enabling them.

Discovery is informational only. It never installs, authenticates, launches a
task, modifies the Node config, or infers trusted argv flags.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Iterable


SUPPORTED_RUNTIMES = {
    "codex": ("codex",),
    "opencode": ("opencode",),
}


@dataclass(frozen=True)
class RuntimeDiscoveryResult:
    runtime_id: str
    available: bool
    executable: str | None
    version: str | None
    status: str
    detail: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _minimal_probe_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "NO_COLOR": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def discover_runtime(runtime_id: str, *, timeout_seconds: float = 5.0) -> RuntimeDiscoveryResult:
    if runtime_id not in SUPPORTED_RUNTIMES:
        raise ValueError("unsupported Runtime; supported values are codex and opencode")
    if timeout_seconds <= 0 or timeout_seconds > 15:
        raise ValueError("probe timeout must be between 0 and 15 seconds")

    executable = None
    for candidate in SUPPORTED_RUNTIMES[runtime_id]:
        executable = shutil.which(candidate)
        if executable:
            break
    if not executable:
        return RuntimeDiscoveryResult(
            runtime_id, False, None, None, "not_found",
            "Install the Runtime using its official distribution channel.",
        )

    try:
        completed = subprocess.run(
            [executable, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_minimal_probe_env(),
            shell=False,
            check=False,
            timeout=timeout_seconds,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return RuntimeDiscoveryResult(
            runtime_id, True, executable, None, "probe_timeout",
            "Executable exists but did not return --version before timeout.",
        )
    except OSError as exc:
        return RuntimeDiscoveryResult(
            runtime_id, True, executable, None, "probe_error",
            type(exc).__name__,
        )

    output = (completed.stdout or "").strip()
    version = output.splitlines()[0][:160] if output else None
    if completed.returncode != 0:
        return RuntimeDiscoveryResult(
            runtime_id, True, executable, version, "probe_failed",
            f"--version exited with code {completed.returncode}.",
        )
    return RuntimeDiscoveryResult(
        runtime_id, True, executable, version, "detected",
        "Executable detected. Runtime arguments and authentication still require administrator validation.",
    )


def discover_all(runtime_ids: Iterable[str] = ("codex", "opencode")) -> list[dict]:
    return [discover_runtime(runtime_id).to_dict() for runtime_id in runtime_ids]
