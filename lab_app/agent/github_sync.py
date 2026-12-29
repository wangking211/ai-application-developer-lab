"""LAB-005H: read-only PR, review, thread and CI synchronization.

Provider methods must use an authenticated GitHub App installation context.
This module never mutates PRs, branches, reviews, merge state or deployments.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Protocol
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GitHubReadProvider(Protocol):
    def fetch_pr(self, repository: str, pr_number: int) -> dict: ...
    def list_reviews(self, repository: str, pr_number: int) -> list[dict]: ...
    def list_review_threads(self, repository: str, pr_number: int) -> list[dict]: ...
    def get_commit_status(self, repository: str, commit_sha: str) -> list[dict]: ...
    def list_workflow_runs(self, repository: str, commit_sha: str) -> list[dict]: ...


@dataclass
class PullRequestSnapshot:
    snapshot_id: str
    tenant_id: str
    repository: str
    pr_number: int
    pr_url: str
    state: str
    draft: bool
    merged: bool
    base_branch: str
    base_sha: str
    head_branch: str
    head_sha: str
    expected_head_sha: str
    head_matches_reviewed_manifest: bool
    review_state: str
    unresolved_threads: int
    check_state: str
    checks: list[dict]
    workflow_runs: list[dict]
    synced_at: str


def _review_state(reviews: list[dict]) -> str:
    # Latest submitted review by each reviewer wins; COMMENT is not approval.
    latest = {}
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login") if isinstance(user, dict) else review.get("author")
        state = str(review.get("state", "")).upper()
        submitted = review.get("submitted_at") or review.get("created_at") or ""
        if login and state in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}:
            if login not in latest or submitted >= latest[login][0]:
                latest[login] = (submitted, state)
    states = [item[1] for item in latest.values() if item[1] != "DISMISSED"]
    if "CHANGES_REQUESTED" in states:
        return "changes_requested"
    if "APPROVED" in states:
        return "approved"
    if states:
        return "commented"
    return "pending"


def _check_state(checks: list[dict], runs: list[dict]) -> str:
    states = []
    for item in checks:
        state = str(item.get("state") or item.get("status") or "").lower()
        if state:
            states.append(state)
    for item in runs:
        state = str(item.get("conclusion") or item.get("status") or "").lower()
        if state:
            states.append(state)
    if any(s in {"failure", "failed", "error", "timed_out", "cancelled", "action_required"} for s in states):
        return "failed"
    if any(s in {"queued", "in_progress", "pending", "requested", "waiting"} for s in states):
        return "pending"
    if states and all(s in {"success", "successful", "completed", "neutral", "skipped"} for s in states):
        return "passed"
    return "unknown"


class GitHubPullRequestSyncManager:
    def __init__(self, provider: GitHubReadProvider, state_store):
        self.provider = provider
        self.state_store = state_store

    def sync(self, *, tenant_id: str, repository: str, pr_number: int,
             expected_head_sha: str) -> dict:
        if not all(isinstance(x, str) and x.strip() for x in
                   (tenant_id, repository, expected_head_sha)):
            raise ValueError("tenant, repository and expected head SHA are required")
        if not isinstance(pr_number, int) or pr_number < 1:
            raise ValueError("pr_number must be a positive integer")
        pr = self.provider.fetch_pr(repository, pr_number)
        if not isinstance(pr, dict):
            raise RuntimeError("GitHub PR response is invalid")
        head = pr.get("head") or {}
        base = pr.get("base") or {}
        if not isinstance(head, dict) or not isinstance(base, dict):
            raise RuntimeError("GitHub PR ref metadata is missing")
        head_sha = head.get("sha") or ""
        base_sha = base.get("sha") or ""
        if not head_sha or not base_sha:
            raise RuntimeError("GitHub PR head/base SHA is missing")
        reviews = self.provider.list_reviews(repository, pr_number)
        threads = self.provider.list_review_threads(repository, pr_number)
        checks = self.provider.get_commit_status(repository, head_sha)
        runs = self.provider.list_workflow_runs(repository, head_sha)
        unresolved = sum(
            1 for thread in threads
            if not bool(thread.get("is_resolved", thread.get("isResolved", False)))
        )
        snapshot = PullRequestSnapshot(
            snapshot_id=uuid.uuid4().hex,
            tenant_id=tenant_id,
            repository=repository,
            pr_number=pr_number,
            pr_url=pr.get("html_url") or pr.get("url") or "",
            state=str(pr.get("state", "unknown")),
            draft=bool(pr.get("draft", False)),
            merged=bool(pr.get("merged", False)),
            base_branch=str(base.get("ref") or ""),
            base_sha=base_sha,
            head_branch=str(head.get("ref") or ""),
            head_sha=head_sha,
            expected_head_sha=expected_head_sha,
            head_matches_reviewed_manifest=(head_sha == expected_head_sha),
            review_state=_review_state(reviews),
            unresolved_threads=unresolved,
            check_state=_check_state(checks, runs),
            checks=checks,
            workflow_runs=runs,
            synced_at=_now(),
        )
        payload = asdict(snapshot)
        self.state_store.put(
            tenant_id=tenant_id, namespace="github_pr_snapshot",
            record_id=f"{repository}#{pr_number}", payload=payload)
        return payload

    def get_snapshot(self, *, tenant_id: str, repository: str,
                     pr_number: int) -> dict:
        try:
            return self.state_store.get(
                tenant_id=tenant_id, namespace="github_pr_snapshot",
                record_id=f"{repository}#{pr_number}")
        except KeyError as exc:
            raise PermissionError("PR snapshot is not available to this tenant") from exc
