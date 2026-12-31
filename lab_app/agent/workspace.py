"""Isolated Git worktrees and safe file operations for LAB-005B.

Repositories must be registered by trusted application code as local paths.
This module never clones remote URLs, invokes a shell, runs project scripts,
or merges/pushes/deploys code. Writes are exposed only through ToolRouter.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import os
import re
import shutil
import subprocess
import uuid
from typing import Any


MAX_FILE_BYTES = 256 * 1024
MAX_GIT_OUTPUT_BYTES = 128 * 1024
SENSITIVE_NAMES = {
    ".env", ".env.local", ".env.production", "id_rsa", "id_ed25519",
    "credentials", "secrets", "secret", "token", "tokens",
}
BLOCKED_PARTS = {".git", ".ssh", ".aws", ".azure", ".kube", "__pycache__"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def require_commit_sha(value: str) -> str:
    """Only full lowercase Git object IDs (SHA-1 or SHA-256), never refs."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
        raise ValueError("a full immutable Git commit SHA is required")
    return value


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9-]+", "-", value.strip()).strip("-").lower()
    if not slug:
        raise ValueError("identifier has no safe characters")
    return slug[:48]


@dataclass(frozen=True)
class RepositoryRegistration:
    repository_id: str
    tenant_id: str
    project_id: str
    local_path: str
    default_branch: str = "main"


@dataclass
class WorkspaceRecord:
    workspace_id: str
    tenant_id: str
    project_id: str
    repository_id: str
    task_id: str
    worktree_path: str
    branch: str
    base_commit: str
    status: str
    created_at: str


class WorkspaceManager:
    """Manage isolated worktrees below one administrator-owned workspace root."""

    def __init__(self, workspace_root: str | Path, *, command_timeout: int = 20,
                 state_store=None):
        if command_timeout < 1 or command_timeout > 120:
            raise ValueError("command_timeout must be between 1 and 120 seconds")
        git = shutil.which("git")
        if not git:
            raise RuntimeError("git executable is required")
        self.git = git
        root = Path(workspace_root).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve(strict=True)
        self.command_timeout = command_timeout
        self.state_store = state_store
        self.repositories: dict[str, RepositoryRegistration] = {}
        self.workspaces: dict[str, WorkspaceRecord] = {}

    def register_repository(self, *, repository_id: str, tenant_id: str,
                            project_id: str, local_path: str | Path,
                            default_branch: str = "main") -> RepositoryRegistration:
        repository_id = _required(repository_id, "repository_id")
        tenant_id = _required(tenant_id, "tenant_id")
        project_id = _required(project_id, "project_id")
        path = Path(local_path).expanduser().resolve(strict=True)
        if not path.is_dir() or not (path / ".git").exists():
            raise ValueError("registered path must be a local Git working repository")
        if self._git(path, ["rev-parse", "--is-inside-work-tree"]).strip() != "true":
            raise ValueError("registered path is not a Git working tree")
        if repository_id in self.repositories:
            raise ValueError("repository_id is already registered")
        registration = RepositoryRegistration(
            repository_id, tenant_id, project_id, str(path),
            _required(default_branch, "default_branch"))
        self.repositories[repository_id] = registration
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="workspace_repositories",
                record_id=repository_id, payload=asdict(registration))
        return registration

    def _git(self, repo_path: Path, args: list[str]) -> str:
        env = os.environ.copy()
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env["GIT_NO_REPLACE_OBJECTS"] = "1"
        try:
            result = subprocess.run(
                [self.git, "-C", str(repo_path), *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=self.command_timeout,
                check=False, shell=False, env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("git operation timed out") from exc
        if len(result.stdout) > MAX_GIT_OUTPUT_BYTES or len(result.stderr) > MAX_GIT_OUTPUT_BYTES:
            raise RuntimeError("git output exceeded limit")
        if result.returncode != 0:
            # Do not echo stderr: it can contain local paths or credential-bearing remotes.
            raise RuntimeError(f"git operation failed ({result.returncode})")
        return result.stdout.decode("utf-8", errors="replace")

    def inspect_repository(self, repository_id: str, *, tenant_id: str) -> dict:
        registration = self._get_repository(repository_id, tenant_id)
        repo = Path(registration.local_path)
        head = self._git(repo, ["rev-parse", "HEAD"]).strip()
        branch = self._git(repo, ["branch", "--show-current"]).strip()
        status = self._git(repo, ["status", "--porcelain=v1", "--untracked-files=all"])
        default_ref = self._git(repo, ["rev-parse", "--verify",
                                       f"{registration.default_branch}^{{commit}}"]).strip()
        return {
            "repository_id": repository_id,
            "project_id": registration.project_id,
            "head_commit": head,
            "current_branch": branch,
            "default_branch": registration.default_branch,
            "default_branch_commit": default_ref,
            "working_tree_clean": not bool(status.strip()),
            "working_tree_status": status[:MAX_GIT_OUTPUT_BYTES],
        }

    def resolve_repository_baseline(self, repository_id: str, *, tenant_id: str,
                                    target_branch: str) -> dict:
        """Resolve the exact registered local branch, not HEAD or a tag/ref expression."""
        registration = self._get_repository(repository_id, tenant_id)
        branch = _required(target_branch, "target_branch")
        if branch.startswith(("-", "refs/")):
            raise ValueError("target_branch must be a local branch name")
        ref = "refs/heads/" + branch
        repo = Path(registration.local_path)
        self._git(repo, ["check-ref-format", ref])
        sha = require_commit_sha(self._git(repo, ["rev-parse", "--verify", ref + "^{commit}"]).strip())
        return {"repository_id": repository_id, "project_id": registration.project_id,
                "target_branch": branch, "base_commit": sha}

    def verify_workspace_baseline(self, workspace_id: str, *, tenant_id: str,
                                  project_id: str, repository_id: str,
                                  expected_base_commit: str) -> str:
        """Verify stored ownership, original base and actual HEAD before/after execution.

        Uncommitted edits are expected; moving HEAD is not authorized.
        """
        expected = require_commit_sha(expected_base_commit)
        repo = self._get_repository(repository_id, tenant_id)
        record = self._workspace(workspace_id, tenant_id)
        if (repo.project_id != project_id or record.project_id != project_id
                or record.repository_id != repository_id or record.status != "active"
                or record.base_commit != expected):
            raise PermissionError("workspace lineage does not match approved baseline")
        path = Path(record.worktree_path).resolve(strict=True)
        if not path.is_relative_to(self.root) or path == self.root:
            raise PermissionError("workspace is outside managed root")
        if Path(self._git(path, ["rev-parse", "--show-toplevel"]).strip()).resolve() != path:
            raise PermissionError("workspace is not the expected Git root")
        common = Path(self._git(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()).resolve()
        registered = Path(self._git(Path(repo.local_path), ["rev-parse", "--path-format=absolute",
                               "--git-common-dir"]).strip()).resolve()
        if common != registered or self._git(path, ["rev-parse", "HEAD"]).strip() != expected:
            raise PermissionError("workspace Git identity or HEAD differs from approved baseline")
        return expected

    def _get_repository(self, repository_id: str, tenant_id: str) -> RepositoryRegistration:
        registration = self.repositories.get(repository_id)
        if registration is None and self.state_store is not None:
            try:
                registration = RepositoryRegistration(**self.state_store.get(
                    tenant_id=tenant_id, namespace="workspace_repositories",
                    record_id=repository_id))
                self.repositories[repository_id] = registration
            except KeyError:
                registration = None
        if registration is None or registration.tenant_id != tenant_id:
            raise PermissionError("repository is not available to this tenant")
        return registration

    def _workspace(self, workspace_id: str, tenant_id: str) -> WorkspaceRecord:
        record = self.workspaces.get(workspace_id)
        if record is None and self.state_store is not None:
            try:
                record = WorkspaceRecord(**self.state_store.get(
                    tenant_id=tenant_id, namespace="workspace_records",
                    record_id=workspace_id))
                self.workspaces[workspace_id] = record
            except KeyError:
                record = None
        if record is None or record.tenant_id != tenant_id:
            raise PermissionError("workspace is not available to this tenant")
        return record

    def create_worktree(self, *, repository_id: str, tenant_id: str,
                        project_id: str, task_id: str,
                        base_ref: str | None = None, expected_base_commit: str | None = None) -> dict:
        registration = self._get_repository(repository_id, tenant_id)
        if registration.project_id != project_id:
            raise PermissionError("project does not own this repository")
        task_id = _required(task_id, "task_id")
        repo = Path(registration.local_path)
        ref = base_ref or registration.default_branch
        ref = _required(ref, "base_ref")
        if ref.startswith("-") or any(ch in ref for ch in ("\x00", "\n", "\r")):
            raise ValueError("invalid base ref")
        if expected_base_commit is not None:
            expected = require_commit_sha(expected_base_commit)
            if ref != expected:
                raise PermissionError("pinned Worktree must use the exact approved commit")
        commit = self._git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"]).strip()
        if expected_base_commit is not None and commit != expected:
            raise PermissionError("approved object is not the expected commit")
        workspace_id = uuid.uuid4().hex
        branch = f"lab/{_safe_slug(task_id)}-{workspace_id[:10]}"
        tenant_dir = self.root / _safe_slug(tenant_id)
        project_dir = tenant_dir / _safe_slug(project_id)
        # Check each component before creating its child; never follow a
        # pre-existing symlink while preparing a workspace destination.
        for directory in (tenant_dir, project_dir):
            if directory.is_symlink():
                raise PermissionError("workspace directory symlinks are blocked")
            directory.mkdir(exist_ok=True)
            if directory.is_symlink() or not directory.resolve(strict=True).is_relative_to(self.root):
                raise PermissionError("workspace root containment check failed")
        path = project_dir / workspace_id
        if path.exists() or path.is_symlink():
            raise FileExistsError("workspace destination already exists")
        # Git creates and checks out the task branch in one bounded operation.
        self._git(repo, ["worktree", "add", "-b", branch, str(path), commit])
        record = WorkspaceRecord(
            workspace_id, tenant_id, project_id, repository_id, task_id,
            str(path.resolve(strict=True)), branch, commit, "active", _now())
        self.workspaces[workspace_id] = record
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="workspace_records",
                record_id=workspace_id, payload=asdict(record))
        return asdict(record)

    @staticmethod
    def _relative_path(relative_path: str) -> PurePosixPath:
        relative_path = _required(relative_path, "relative_path")
        if "\x00" in relative_path or "\\" in relative_path:
            raise ValueError("path must be a POSIX relative path")
        path = PurePosixPath(relative_path)
        if path.is_absolute() or not path.parts or any(part in ("", ".", "..") for part in path.parts):
            raise ValueError("path traversal or absolute path is not allowed")
        lowered = {part.lower() for part in path.parts}
        if lowered.intersection(BLOCKED_PARTS):
            raise PermissionError("protected path")
        if any(part.lower() in SENSITIVE_NAMES or part.lower().startswith(".env.")
               for part in path.parts):
            raise PermissionError("sensitive file access is blocked")
        return path

    def _resolve_file(self, workspace_id: str, tenant_id: str,
                      relative_path: str, *, for_write: bool) -> Path:
        record = self._workspace(workspace_id, tenant_id)
        root = Path(record.worktree_path).resolve(strict=True)
        rel = self._relative_path(relative_path)
        target = root.joinpath(*rel.parts)
        current = root
        for part in rel.parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise PermissionError("symbolic link traversal is blocked")
        if target.is_symlink():
            raise PermissionError("symbolic link targets are blocked")
        resolved_parent = target.parent.resolve(strict=target.parent.exists())
        if not resolved_parent.is_relative_to(root):
            raise PermissionError("path escapes workspace")
        if target.exists() and not target.resolve(strict=True).is_relative_to(root):
            raise PermissionError("path escapes workspace")
        if for_write:
            if target.exists() and not target.is_file():
                raise ValueError("target must be a regular file")
            if not target.parent.exists():
                raise ValueError("parent directory must already exist")
        return target

    def read_file(self, *, workspace_id: str, tenant_id: str,
                  relative_path: str) -> dict:
        target = self._resolve_file(workspace_id, tenant_id, relative_path, for_write=False)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError("workspace file not found")
        data = target.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("file exceeds read size limit")
        return {"path": relative_path, "content": data.decode("utf-8"),
                "size_bytes": len(data)}

    def write_file(self, *, workspace_id: str, tenant_id: str,
                   relative_path: str, content: str) -> dict:
        if not isinstance(content, str):
            raise ValueError("content must be text")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("file exceeds write size limit")
        target = self._resolve_file(workspace_id, tenant_id, relative_path, for_write=True)
        target.write_bytes(data)
        return {"path": relative_path, "size_bytes": len(data), "written": True}

    def export_publication_changes(self, *, workspace_id: str, tenant_id: str,
                                    project_id: str, repository_id: str,
                                    expected_base_commit: str) -> list[dict]:
        """Export bounded UTF-8 changes from a verified, quiescent integration worktree.

        The caller must hold the SoftwareRun publication lock and must have an
        independent approval record. This method never stages or commits files.
        """
        from pathlib import Path
        import stat

        expected = require_commit_sha(expected_base_commit)
        self.verify_workspace_baseline(
            workspace_id, tenant_id=tenant_id, project_id=project_id,
            repository_id=repository_id, expected_base_commit=expected)
        record = self._workspace(workspace_id, tenant_id)
        root = Path(record.worktree_path).resolve(strict=True)
        candidates = set(
            part for part in self._git(root, [
                "diff", "--name-only", "-z", "--no-renames",
                "--no-ext-diff", "--no-textconv", expected, "--"
            ]).split("\0") if part)
        candidates.update(
            part for part in self._git(root, [
                "ls-files", "--others", "--exclude-standard", "-z"
            ]).split("\0") if part)
        if not candidates or len(candidates) > 256:
            raise ValueError("publication requires between 1 and 256 changed files")
        changes, total = [], 0
        for raw_path in sorted(candidates):
            rel = self._relative_path(raw_path)
            path_text = rel.as_posix()
            target = self._resolve_file(
                workspace_id, tenant_id, path_text, for_write=False)
            base_entries = self._git(root, [
                "ls-tree", "-z", expected, "--", path_text
            ]).split("\0")
            base_entry = next((x for x in base_entries if x), "")
            base_mode = None
            if base_entry:
                # The ls-tree command is scoped to one exact path, so only
                # its object header is needed here. Avoid depending on tab
                # escaping or path quoting for unusual filenames.
                header = base_entry.split("\t", 1)[0]
                match = re.match(r"^(100644|100755) blob ([0-9a-f]{40,64})$", header)
                if match is None:
                    raise ValueError("unsupported Git object in publication change")
                mode = match.group(1)
                kind = "blob"
                base_mode = mode
            if target.exists():
                info = target.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or getattr(info, "st_file_attributes", 0) & 0x400):
                    raise ValueError("only ordinary single-link files can be published")
                if info.st_size > 256 * 1024:
                    raise ValueError("publication file exceeds size limit")
                data = target.read_bytes()
                if len(data) > 256 * 1024:
                    raise ValueError("publication file exceeds size limit")
                try:
                    content = data.decode("utf-8", errors="strict")
                except UnicodeDecodeError as exc:
                    raise ValueError("binary files are not supported by this publication adapter") from exc
                mode = "100755" if info.st_mode & stat.S_IXUSR else "100644"
            else:
                if base_mode is None:
                    raise ValueError("changed path disappeared without a tracked base object")
                content, mode = None, base_mode
            total += len(content.encode("utf-8")) if content is not None else 0
            if total > 4 * 1024 * 1024:
                raise ValueError("publication change set exceeds byte limit")
            changes.append({"path": path_text, "content": content, "mode": mode})
        self.verify_workspace_baseline(
            workspace_id, tenant_id=tenant_id, project_id=project_id,
            repository_id=repository_id, expected_base_commit=expected)
        return changes

    def git_status(self, *, workspace_id: str, tenant_id: str) -> dict:
        record = self._workspace(workspace_id, tenant_id)
        status = self._git(Path(record.worktree_path),
                           ["status", "--porcelain=v1", "--untracked-files=all"])
        diff_stat = self._git(Path(record.worktree_path), ["diff", "--stat"])
        return {"workspace_id": workspace_id, "branch": record.branch,
                "status": status[:MAX_GIT_OUTPUT_BYTES],
                "diff_stat": diff_stat[:MAX_GIT_OUTPUT_BYTES]}

    def remove_worktree(self, *, workspace_id: str, tenant_id: str) -> dict:
        record = self._workspace(workspace_id, tenant_id)
        repo = Path(self.repositories[record.repository_id].local_path)
        path = Path(record.worktree_path)
        if not path.resolve(strict=True).is_relative_to(self.root):
            raise PermissionError("worktree path escapes workspace root")
        self._git(repo, ["worktree", "remove", "--force", str(path)])
        self._git(repo, ["branch", "-D", record.branch])
        record.status = "removed"
        return {"workspace_id": workspace_id, "status": record.status}


def build_workspace_tool_router(manager: WorkspaceManager,
                                workspaces: dict[str, dict] | None = None):
    """Expose read/status as low risk and writes/removal as approval-gated actions."""
    from lab_app.agent.tool_router import ToolDefinition, ToolRouter

    if not isinstance(manager, WorkspaceManager):
        raise ValueError("WorkspaceManager is required")
    registry = workspaces if workspaces is not None else {}
    if not isinstance(registry, dict) or not registry:
        raise ValueError("workspace registry must contain at least one assigned workspace")
    allowed_tenants = tuple(sorted({
        item.get("tenant_id") for item in registry.values()
        if isinstance(item, dict) and isinstance(item.get("tenant_id"), str)
        and item.get("tenant_id")
    }))
    if not allowed_tenants:
        raise ValueError("workspace registry has no valid tenant assignments")
    router = ToolRouter(max_calls_per_actor=100, max_executions=2000)

    def lookup(actor, workspace_id):
        metadata = registry.get(workspace_id)
        if metadata is None or metadata.get("tenant_id") != actor.tenant_id:
            raise PermissionError("workspace is not available to this tenant")
        return metadata

    def read(actor, workspace_id, relative_path):
        lookup(actor, workspace_id)
        return manager.read_file(workspace_id=workspace_id, tenant_id=actor.tenant_id,
                                 relative_path=relative_path)

    def status(actor, workspace_id):
        lookup(actor, workspace_id)
        return manager.git_status(workspace_id=workspace_id, tenant_id=actor.tenant_id)

    def write(actor, workspace_id, relative_path, content):
        lookup(actor, workspace_id)
        return manager.write_file(workspace_id=workspace_id, tenant_id=actor.tenant_id,
                                  relative_path=relative_path, content=content)

    def remove(actor, workspace_id):
        lookup(actor, workspace_id)
        result = manager.remove_worktree(workspace_id=workspace_id,
                                         tenant_id=actor.tenant_id)
        registry.pop(workspace_id, None)
        return result

    router.register(ToolDefinition(
        "workspace_read_file", "Read a bounded UTF-8 file in an owned worktree",
        read, {"workspace_id": str, "relative_path": str},
        required_roles=("developer", "engineering_lead", "reviewer"),
        with_actor=True, allow_idempotency=False, allowed_tenants=allowed_tenants))
    router.register(ToolDefinition(
        "workspace_git_status", "Read Git status and diff summary for an owned worktree",
        status, {"workspace_id": str},
        required_roles=("developer", "engineering_lead", "reviewer"),
        with_actor=True, allow_idempotency=False, allowed_tenants=allowed_tenants))
    router.register(ToolDefinition(
        "workspace_write_file", "Write a bounded UTF-8 file in an owned worktree",
        write, {"workspace_id": str, "relative_path": str, "content": str},
        required_roles=("developer", "engineering_lead"),
        risk_level="high", with_actor=True, allow_idempotency=False, allowed_tenants=allowed_tenants))
    router.register(ToolDefinition(
        "workspace_remove", "Remove an owned isolated worktree and its task branch",
        remove, {"workspace_id": str},
        required_roles=("engineering_lead",), risk_level="high",
        with_actor=True, allow_idempotency=False, allowed_tenants=allowed_tenants))
    return router


def create_workspace_for_approved_delivery(manager: WorkspaceManager,
                                           delivery_result: dict[str, Any], *,
                                           repository_id: str, tenant_id: str,
                                           task_id: str, base_ref: str | None = None) -> dict:
    """Bridge LAB-005A's approved delivery into a LAB-005B isolated workspace.

    This is a trusted application service function, not an Agent-callable tool.
    It never trusts project or tenant values supplied by an Agent.
    """
    if not isinstance(manager, WorkspaceManager) or not isinstance(delivery_result, dict):
        raise ValueError("manager and delivery result are required")
    gate = delivery_result.get("review_gate")
    manifest = delivery_result.get("delivery")
    if not isinstance(gate, dict) or gate.get("status") != "approved":
        raise PermissionError("LAB-005A human review must be approved")
    if not isinstance(manifest, dict) or manifest.get("delivery_status") != "approved_for_next_stage":
        raise PermissionError("delivery is not approved for the next stage")
    trusted_tenant = _required(tenant_id, "tenant_id")
    if delivery_result.get("tenant_id") != trusted_tenant:
        raise PermissionError("delivery tenant does not match trusted context")
    registration = manager._get_repository(repository_id, trusted_tenant)
    project_id = delivery_result.get("project_id")
    if project_id != registration.project_id:
        raise PermissionError("delivery project does not own the registered repository")
    return manager.create_worktree(
        repository_id=repository_id,
        tenant_id=trusted_tenant,
        project_id=registration.project_id,
        task_id=task_id,
        base_ref=base_ref,
    )

