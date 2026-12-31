"""Container-backed test sandbox for LAB-005D.

Only administrator-registered test profiles can run. The model chooses a profile
ID, never a command, image, mount, environment variable or container flag.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import shutil
import threading
import uuid

from lab_app.agent.workspace import WorkspaceManager
from lab_app.agent.process_scope import execute_scope
from lab_app.agent.container_lifecycle import DockerLifecycle, ContainerEvidenceError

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
        # A capability-dropped container root cannot bypass permissions on
        # a POSIX service account's private worktree. Match its effective
        # numeric identity rather than chmod-ing the workspace or granting caps.
        user = (["--user",f"{os.geteuid()}:{os.getegid()}"]
                if hasattr(os,"geteuid") and hasattr(os,"getegid") else [])
        return [
            self.engine, "create",
            "--network=none",
            "--pull=never",
            "--restart=no",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            *user,
            f"--pids-limit={profile.pids_limit}",
            f"--memory={profile.memory_limit}",
            f"--cpus={profile.cpu_limit}",
            f"--tmpfs=/tmp:rw,noexec,nosuid,size={profile.tmpfs_size}",
            "--mount", f"type=bind,src={path},dst=/workspace",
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
        result = {"root_exit_observed":False,"container_exit_verified":False,
                  "container_removed_verified":False,"container_normal_exit_verified":False}
        cancelled = lambda: cancel_event is not None and cancel_event.is_set()
        observe = process_observer or (lambda *_:None)
        try:
            if cancelled():
                record.status = "cancelled"
                record.error = "execution cancelled before spawn"
                record.finished_at = _now()
                return {**asdict(record), **result}
            with DockerLifecycle(self.engine,tenant_id=tenant_id,execution_id=test_id,
                                 command_timeout=self.command_timeout) as life:
                try:
                    life.create(command[2:],observe,cancelled)
                    if cancelled():
                        record.status = "cancelled"
                    else:
                        scope = life.attach(cancelled)
                        result.update(execute_scope(
                            scope, kind="container_cli", timeout=profile.timeout_seconds,
                            max_output=MAX_SANDBOX_OUTPUT_BYTES, success_status="passed",
                            cancelled=cancelled, process_observer=process_observer,on_output=on_output))
                        record.status, record.exit_code, record.output = (
                            result["status"],result["exit_code"],result["output"])
                except (ContainerEvidenceError, OSError) as exc:
                    record.status = "cancelled" if cancelled() else "execution_uncertain"
                    record.error = str(exc) if isinstance(exc,ContainerEvidenceError) else type(exc).__name__
                finally:
                    if life.container_id is not None:
                        try:
                            result.update(life.cleanup(result,observe))
                        except (ContainerEvidenceError,OSError) as exc:
                            record.status = "execution_uncertain"
                            record.error = str(exc) if isinstance(exc,ContainerEvidenceError) else type(exc).__name__
                if (record.status in ("passed","failed") and
                        result.get("container_normal_exit_verified") is not True):
                    record.status = "execution_uncertain"
            if record.status != "passed" and record.error is None:
                record.error = "sandbox test or container lifecycle did not complete cleanly"
        except BaseException as exc:
            record.status = "failed"
            record.error = type(exc).__name__
            raise
        finally:
            record.finished_at = _now()
        result.pop("status",None)
        return {**asdict(record), **result}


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

