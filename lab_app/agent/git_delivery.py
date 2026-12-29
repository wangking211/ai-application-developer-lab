"""LAB-005F: Git change manifests and independently reviewed delivery records.

Read-only with respect to Git: no add, commit, push, PR creation, merge or release.
The module binds a workspace diff snapshot to quality evidence and reviewer decisions.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import subprocess
import uuid

from lab_app.agent.workspace import WorkspaceManager, SENSITIVE_NAMES, BLOCKED_PARTS


MAX_DIFF_BYTES = 1024 * 1024
MAX_CHANGED_FILES = 500
MAX_FILE_HASH_BYTES = 2 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _git(manager: WorkspaceManager, repo: Path, args: list[str]) -> str:
    return manager._git(repo, args)


def _safe_changed_path(value: str) -> str:
    if not value or value.startswith("/") or "\x00" in value or "\\" in value:
        raise ValueError("invalid changed file path")
    path = PurePosixPath(value)
    if any(part in ("", ".", "..") for part in path.parts):
        raise ValueError("path traversal in changed file path")
    lowered = {part.lower() for part in path.parts}
    if lowered.intersection(BLOCKED_PARTS) or any(
        part.lower() in SENSITIVE_NAMES or part.lower().startswith(".env.")
        for part in path.parts
    ):
        raise PermissionError("sensitive or protected file is included in changes")
    return value


@dataclass
class ChangeManifest:
    manifest_id: str
    tenant_id: str
    project_id: str
    workspace_id: str
    repository_id: str
    branch: str
    base_commit: str
    head_commit: str
    created_at: str
    changed_files: list[dict]
    diff_sha256: str
    change_set_sha256: str
    diff_bytes: int
    diff_excerpt: str
    untracked_files: list[dict]
    status: str = "draft"


@dataclass
class DeliveryReview:
    review_id: str
    manifest_id: str
    tenant_id: str
    author_id: str
    status: str
    quality_evidence_id: str | None
    quality_gate_status: str
    submitted_at: str
    reviewer_id: str | None = None
    reviewer_comment: str = ""
    reviewed_at: str | None = None


class GitDeliveryManager:
    """Create immutable-in-memory change snapshots and independent review records."""

    def __init__(self, workspace_manager: WorkspaceManager, quality_manager=None,
                 state_store=None):
        self.workspace_manager = workspace_manager
        self.quality_manager = quality_manager
        self.state_store = state_store
        self.manifests: dict[str, ChangeManifest] = {}
        self.reviews: dict[str, DeliveryReview] = {}

    def create_manifest(self, *, workspace_id: str, tenant_id: str,
                        quality_evidence_id: str | None = None) -> dict:
        workspace = self.workspace_manager._workspace(workspace_id, tenant_id)
        if workspace.status != "active":
            raise PermissionError("workspace is not active")
        registration = self.workspace_manager._get_repository(
            workspace.repository_id, tenant_id)
        repo = Path(workspace.worktree_path).resolve(strict=True)
        if not repo.is_dir() or not repo.is_relative_to(self.workspace_manager.root):
            raise PermissionError("worktree is outside managed workspace root")
        current_branch = _git(self.workspace_manager, repo, ["branch", "--show-current"]).strip()
        if current_branch != workspace.branch:
            raise PermissionError("worktree branch does not match workspace assignment")
        head = _git(self.workspace_manager, repo, ["rev-parse", "HEAD"]).strip()
        base = workspace.base_commit
        # Compare the task base to the current worktree, including staged and unstaged
        # tracked changes. External diff drivers and rename heuristics are disabled.
        raw_status = _git(self.workspace_manager, repo, [
            "status", "--porcelain=v1", "--untracked-files=all"
        ])
        lines = [line for line in raw_status.splitlines() if line]
        if len(lines) > MAX_CHANGED_FILES:
            raise ValueError("changed file count exceeds limit")
        changed = []
        untracked = []
        for line in lines:
            if len(line) < 4:
                raise ValueError("unexpected git status record")
            status_code, raw_path = line[:2], line[3:]
            # Quoted Git paths are ambiguous to parse safely; require a clean,
            # unquoted path representation rather than guessing escape semantics.
            if raw_path.startswith('"') or raw_path.endswith('"'):
                raise ValueError("quoted Git paths require manual path normalization")
            path = _safe_changed_path(raw_path)
            entry = {"path": path, "status": status_code}
            if status_code == "??":
                target = repo.joinpath(*PurePosixPath(path).parts)
                if target.is_symlink() or not target.is_file():
                    raise PermissionError("untracked symlink or non-file is not allowed")
                resolved = target.resolve(strict=True)
                if not resolved.is_relative_to(repo):
                    raise PermissionError("untracked file escapes worktree")
                data = target.read_bytes()
                if len(data) > MAX_FILE_HASH_BYTES:
                    raise ValueError("untracked file exceeds manifest hash limit")
                untracked.append({**entry, "size_bytes": len(data),
                                  "sha256": sha256(data).hexdigest()})
            else:
                changed.append(entry)
        diff = _git(self.workspace_manager, repo, [
            "diff", "--no-ext-diff", "--no-color", "--no-renames",
            "--no-ext-diff", base, "--",
        ])
        staged = _git(self.workspace_manager, repo, [
            "diff", "--cached", "--no-ext-diff", "--no-color", "--no-renames",
            base, "--",
        ])
        combined = (diff + "\n" + staged).encode("utf-8")
        if len(combined) > MAX_DIFF_BYTES:
            raise ValueError("diff exceeds manifest size limit")
        # Optional quality evidence must be from the same tenant and workspace.
        gate_status = "missing"
        if quality_evidence_id:
            if self.quality_manager is None:
                raise ValueError("quality manager is not configured")
            evidence = self.quality_manager.get_evidence(quality_evidence_id, tenant_id)
            if evidence["workspace_id"] != workspace_id:
                raise PermissionError("quality evidence belongs to another workspace")
            gate_status = evidence["gate_status"]
        diff_hash = sha256(combined).hexdigest()
        change_set_payload = "\\n".join([
            diff_hash,
            *[f"{item['path']}:{item['sha256']}:{item['size_bytes']}"
              for item in sorted(untracked, key=lambda item: item["path"])],
        ]).encode("utf-8")
        manifest = ChangeManifest(
            manifest_id=uuid.uuid4().hex,
            tenant_id=tenant_id,
            project_id=workspace.project_id,
            workspace_id=workspace_id,
            repository_id=workspace.repository_id,
            branch=workspace.branch,
            base_commit=base,
            head_commit=head,
            created_at=_now(),
            changed_files=changed,
            diff_sha256=diff_hash,
            change_set_sha256=sha256(change_set_payload).hexdigest(),
            diff_bytes=len(combined),
            diff_excerpt=combined.decode("utf-8", errors="replace")[:12000],
            untracked_files=untracked,
        )
        self.manifests[manifest.manifest_id] = manifest
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="git_change_manifests",
                record_id=manifest.manifest_id, payload=asdict(manifest))
        return {**asdict(manifest), "quality_gate_status": gate_status}

    def submit_for_review(self, *, manifest_id: str, tenant_id: str,
                          author_id: str, quality_evidence_id: str | None = None) -> dict:
        manifest_data = self.get_manifest(manifest_id, tenant_id)
        manifest = self.manifests[manifest_id]
        if not author_id or not author_id.strip():
            raise ValueError("author_id is required")
        gate_status = "missing"
        if quality_evidence_id:
            if self.quality_manager is None:
                raise ValueError("quality manager is not configured")
            evidence = self.quality_manager.get_evidence(quality_evidence_id, tenant_id)
            if evidence["workspace_id"] != manifest.workspace_id:
                raise PermissionError("quality evidence belongs to another workspace")
            gate_status = evidence["gate_status"]
            if gate_status != "passed":
                raise PermissionError("quality gate must pass before review submission")
        review = DeliveryReview(
            review_id=uuid.uuid4().hex,
            manifest_id=manifest_id,
            tenant_id=tenant_id,
            author_id=author_id,
            status="awaiting_review",
            quality_evidence_id=quality_evidence_id,
            quality_gate_status=gate_status,
            submitted_at=_now(),
        )
        self.reviews[review.review_id] = review
        manifest.status = "awaiting_review"
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="git_delivery_reviews",
                record_id=review.review_id, payload=asdict(review))
            self.state_store.put(
                tenant_id=tenant_id, namespace="git_change_manifests",
                record_id=manifest.manifest_id, payload=asdict(manifest))
        return asdict(review)

    def decide_review(self, *, review_id: str, tenant_id: str,
                      reviewer_id: str, approved: bool, comment: str = "") -> dict:
        review_data = self.get_review(review_id, tenant_id)
        review = self.reviews[review_id]
        if review.status != "awaiting_review":
            raise ValueError("delivery review is not pending")
        if not reviewer_id or reviewer_id.strip() == review.author_id:
            raise PermissionError("author cannot approve their own delivery")
        if not isinstance(approved, bool) or not isinstance(comment, str) or len(comment) > 4000:
            raise ValueError("invalid review decision")
        if approved and review.quality_gate_status != "passed":
            raise PermissionError("a passed quality gate is required for approval")
        review.reviewer_id = reviewer_id
        review.reviewer_comment = comment
        review.reviewed_at = _now()
        review.status = "approved_for_merge" if approved else "changes_requested"
        manifest = self.manifests.get(review.manifest_id)
        if manifest is None:
            self.get_manifest(review.manifest_id, tenant_id)
            manifest = self.manifests[review.manifest_id]
        manifest.status = review.status
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="git_delivery_reviews",
                record_id=review.review_id, payload=asdict(review))
            self.state_store.put(
                tenant_id=tenant_id, namespace="git_change_manifests",
                record_id=manifest.manifest_id, payload=asdict(manifest))
        return asdict(review)

    def get_manifest(self, manifest_id: str, tenant_id: str) -> dict:
        item = self.manifests.get(manifest_id)
        if item is None and self.state_store is not None:
            try:
                item = ChangeManifest(**self.state_store.get(
                    tenant_id=tenant_id, namespace="git_change_manifests",
                    record_id=manifest_id))
                self.manifests[manifest_id] = item
            except KeyError:
                item = None
        if item is None or item.tenant_id != tenant_id:
            raise PermissionError("change manifest is not available to this tenant")
        return asdict(item)

    def get_review(self, review_id: str, tenant_id: str) -> dict:
        item = self.reviews.get(review_id)
        if item is None and self.state_store is not None:
            try:
                item = DeliveryReview(**self.state_store.get(
                    tenant_id=tenant_id, namespace="git_delivery_reviews",
                    record_id=review_id))
                self.reviews[review_id] = item
            except KeyError:
                item = None
        if item is None or item.tenant_id != tenant_id:
            raise PermissionError("delivery review is not available to this tenant")
        return asdict(item)
