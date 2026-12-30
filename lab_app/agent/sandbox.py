"""Container-backed test sandbox for LAB-005D.

Only administrator-registered test profiles can run. The model chooses a profile
ID, never a command, image, mount, environment variable or container flag.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid

from lab_app.agent.workspace import WorkspaceManager

MAX_SANDBOX_OUTPUT_BYTES = 512 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class TestProfile:
    profile_id: str
    image: str
    argv: tuple[str, ...]
    timeout_seconds: int = 600
    memory_limit: str = "1g"
    cpu_limit: str = "2"
    pids_limit: int = 128
    tmpfs_size: str = "256m"

    def validate(self) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", self.profile_id):
            raise ValueError("invalid test profile id")
        if not re.fullmatch(r"[^\s]+@sha256:[a-f0-9]{64}", self.image) or self.image.startswith("-"):
            raise ValueError("container image must be pinned by sha256 digest")
        if not self.argv or any(not isinstance(arg, str) or not arg for arg in self.argv):
            raise ValueError("test profile argv must be a non-empty fixed string list")
        if self.timeout_seconds < 1 or self.timeout_seconds > 3600:
            raise ValueError("timeout_seconds must be between 1 and 3600")
        if not re.fullmatch(r"[1-9][0-9]*[mMgG]", self.memory_limit):
            raise ValueError("invalid memory limit")
        if not re.fullmatch(r"[0-9]+(?:\\.[0-9]+)?", self.cpu_limit):
            raise ValueError("invalid CPU limit")
        if self.pids_limit < 16 or self.pids_limit > 1024:
            raise ValueError("pids_limit outside allowed range")
        if not re.fullmatch(r"[1-9][0-9]*[mMgG]", self.tmpfs_size):
            raise ValueError("invalid tmpfs size")


@dataclass
class SandboxTestRecord:
    test_id: str
    tenant_id: str
    workspace_id: str
    profile_id: str
    status: str
    started_at: str
    finished_at: str | None = None
    exit_code: int | None = None
    output: str = ""
    error: str | None = None


class ContainerTestRunner:
    """Run fixed test profiles with no network and a constrained container."""

    def __init__(self, workspace_manager: WorkspaceManager, profiles: list[TestProfile],
                 *, engine: str = "docker", command_timeout: int = 30):
        self.workspace_manager = workspace_manager
        self.engine = shutil.which(engine)
        if not self.engine:
            raise FileNotFoundError("configured container engine was not found")
        if command_timeout < 1 or command_timeout > 120:
            raise ValueError("command_timeout must be between 1 and 120 seconds")
        self.command_timeout = command_timeout
        self.profiles = {}
        for profile in profiles:
            profile.validate()
            if profile.profile_id in self.profiles:
                raise ValueError("test profile id must be unique")
            self.profiles[profile.profile_id] = profile
        self.records: dict[str, SandboxTestRecord] = {}
        self._records_lock = threading.Lock()

    def list_profiles(self) -> list[dict]:
        return [{"profile_id": p.profile_id, "image": p.image,
                 "timeout_seconds": p.timeout_seconds, "argv": list(p.argv)}
                for p in self.profiles.values()]

    def build_command(self, workspace_path: str, profile: TestProfile) -> list[str]:
        path = Path(workspace_path).resolve(strict=True)
        if not path.is_dir() or not path.is_relative_to(self.workspace_manager.root):
            raise PermissionError("workspace path is outside managed root")
        if "," in str(path):
            raise ValueError("workspace path cannot contain commas for container mount syntax")
        return [
            self.engine, "run", "--rm",
            "--network=none",
            "--pull=never",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={profile.pids_limit}",
            f"--memory={profile.memory_limit}",
            f"--cpus={profile.cpu_limit}",
            f"--tmpfs=/tmp:rw,noexec,nosuid,size={profile.tmpfs_size}",
            "--mount", f"type=bind,src={path},dst=/workspace,rw",
            "--workdir=/workspace",
            "--env=CI=1",
            "--env=HOME=/tmp",
            profile.image,
            *profile.argv,
        ]

    def run(self, *, profile_id: str, workspace_id: str, tenant_id: str,
            cancel_event=None, on_output=None, execution_id: str | None = None,
            process_observer=None) -> dict:
        profile = self.profiles.get(profile_id)
        if profile is None:
            raise PermissionError("test profile is not registered")
        workspace = self.workspace_manager._workspace(workspace_id, tenant_id)
        if workspace.status != "active":
            raise PermissionError("workspace is not active")
        command = self.build_command(workspace.worktree_path, profile)
        if execution_id is not None and (not isinstance(execution_id, str)
                                          or not re.fullmatch(r"[a-f0-9]{32}", execution_id)):
            raise ValueError("invalid execution identity")
        test_id = execution_id if execution_id is not None else uuid.uuid4().hex
        record = SandboxTestRecord(
            test_id, tenant_id, workspace_id, profile_id, "running", _now())
        with self._records_lock:
            if test_id in self.records:
                raise PermissionError("execution identity already used by this runner")
            self.records[test_id] = record
        process = None
        chunks: queue.Queue[bytes | None] = queue.Queue(maxsize=64)
        output_parts: list[str] = []
        output_size = 0
        try:
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", "/tmp"),
                "DOCKER_CONFIG": os.devnull,
                "DOCKER_CONTENT_TRUST": "0",
            }
            if cancel_event is not None and cancel_event.is_set():
                record.status = "cancelled"
                record.error = "execution cancelled before spawn"
                record.finished_at = _now()
                return {**asdict(record), "root_exit_observed": False}
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, shell=False, env=env,
                start_new_session=(os.name != "nt"),
            )
            if process_observer is not None:
                process_observer("process_root_spawned", {"kind":"container_cli", "pid":process.pid})
            assert process.stdout is not None

            def read_output():
                try:
                    for chunk in iter(lambda: process.stdout.readline(), b""):
                        chunks.put(chunk)
                finally:
                    process.stdout.close()
                    chunks.put(None)

            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            deadline = time.monotonic() + profile.timeout_seconds
            stream_closed = False
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self._terminate(process)
                    record.status = "cancelled"
                    break
                if time.monotonic() >= deadline:
                    self._terminate(process)
                    record.status = "timed_out"
                    break
                try:
                    chunk = chunks.get(timeout=0.05)
                except queue.Empty:
                    chunk = b""
                if chunk is None:
                    stream_closed = True
                elif chunk:
                    output_size += len(chunk)
                    if output_size > MAX_SANDBOX_OUTPUT_BYTES:
                        self._terminate(process)
                        record.status = "output_limited"
                        break
                    decoded = chunk.decode("utf-8", errors="replace")
                    output_parts.append(decoded)
                    if on_output is not None:
                        on_output(decoded)
                if process.poll() is not None and stream_closed:
                    break
            if record.status == "running":
                record.exit_code = process.wait(timeout=5)
                record.status = "passed" if record.exit_code == 0 else "failed"
            else:
                record.exit_code = process.poll()
            record.output = "".join(output_parts)
            if record.status not in ("passed",):
                record.error = "sandbox test did not pass"
            if record.status != "running":
                drain_deadline = time.monotonic() + 1
                while reader.is_alive() and time.monotonic() < drain_deadline:
                    try:
                        chunks.get(timeout=0.05)
                    except queue.Empty:
                        pass
                reader.join(timeout=1)
        except Exception as exc:
            if process is not None:
                self._terminate(process)
            record.status = "failed"
            record.error = type(exc).__name__
            raise
        finally:
            record.finished_at = _now()
            root_exit_observed = process is not None and process.poll() is not None
            if process is not None and process_observer is not None:
                process_observer("process_root_exited" if root_exit_observed else "process_root_exit_unobserved",
                    {"kind":"container_cli", "pid":process.pid, "exit_code":process.poll(),
                     "process_tree_verified":False})
        return {**asdict(record), "root_exit_observed": root_exit_observed}

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        if process.poll() is not None:
            return
        try:
            if os.name == "nt":
                process.terminate()
            else:
                import signal
                os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=3)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        try:
            process.wait(timeout=3)
        except Exception:
            pass


def build_sandbox_test_tool_router(runner: ContainerTestRunner,
                                   workspace_registry: dict[str, dict]):
    """Expose registered test profiles only behind a high-risk approval."""
    from lab_app.agent.tool_router import ToolDefinition, ToolRouter

    if not isinstance(workspace_registry, dict) or not workspace_registry:
        raise ValueError("workspace registry must contain assigned workspaces")
    allowed_tenants = tuple(sorted({
        item.get("tenant_id") for item in workspace_registry.values()
        if isinstance(item, dict) and isinstance(item.get("tenant_id"), str)
        and item.get("tenant_id")
    }))
    if not allowed_tenants:
        raise ValueError("workspace registry has no valid tenant assignments")
    router = ToolRouter(max_calls_per_actor=30, max_executions=500)

    def run_profile(actor, profile_id, workspace_id):
        workspace = workspace_registry.get(workspace_id)
        if workspace is None or workspace.get("tenant_id") != actor.tenant_id:
            raise PermissionError("workspace is not available to this tenant")
        return runner.run(profile_id=profile_id, workspace_id=workspace_id,
                          tenant_id=actor.tenant_id)

    router.register(ToolDefinition(
        "sandbox_run_test_profile",
        "Run an administrator-approved test profile in an isolated container",
        run_profile,
        {"profile_id": str, "workspace_id": str},
        required_roles=("engineering_lead", "test_engineer"),
        risk_level="high",
        with_actor=True,
        allow_idempotency=False,
        allowed_tenants=allowed_tenants,
    ))
    return router

