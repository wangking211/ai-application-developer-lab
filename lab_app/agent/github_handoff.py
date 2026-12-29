"""LAB-005G: guarded GitHub pull-request handoff.

The provider is injected by trusted application code. This module never pushes,
merges, enables auto-merge, or deploys. It creates draft PRs only after the
local LAB-005F review and LAB-005E quality gate are approved.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Protocol
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GitProvider(Protocol):
    def resolve_ref(self, repository: str, ref: str) -> str: ...
    def compare(self, repository: str, base: str, head: str) -> dict: ...
    def create_pull_request(self, *, repository: str, title: str, body: str,
                            head: str, base: str, draft: bool) -> dict: ...


@dataclass
class PullRequestHandoff:
    handoff_id: str
    manifest_id: str
    tenant_id: str
    repository: str
    head_branch: str
    base_branch: str
    expected_head_sha: str
    base_sha: str
    change_set_sha256: str
    quality_evidence_id: str
    review_id: str
    status: str
    created_at: str
    pr_number: int | None = None
    pr_url: str | None = None
    provider_head_sha: str | None = None


class GitHubHandoffManager:
    """Create an idempotent draft PR handoff for an already-pushed branch."""

    def __init__(self, delivery_manager, quality_manager, provider: GitProvider,
                 state_store=None):
        self.delivery_manager = delivery_manager
        self.quality_manager = quality_manager
        self.provider = provider
        self.state_store = state_store
        self.handoffs: dict[str, PullRequestHandoff] = {}
        self.by_manifest: dict[tuple[str, str], str] = {}

    def create_draft_pull_request(self, *, manifest_id: str, review_id: str,
                                  tenant_id: str, repository: str,
                                  base_branch: str, title: str,
                                  summary: str = "") -> dict:
        if not all(isinstance(x, str) and x.strip() for x in (
            tenant_id, repository, base_branch, title
        )):
            raise ValueError("tenant, repository, base branch and title are required")
        if len(title) > 240 or len(summary) > 12000:
            raise ValueError("PR title or summary exceeds limit")
        key = (tenant_id, manifest_id)
        existing_id = self.by_manifest.get(key)
        if existing_id:
            return asdict(self.handoffs[existing_id])
        if self.state_store is not None:
            persisted = self.state_store.get_by_idempotency_key(
                tenant_id=tenant_id, namespace="github_handoff",
                idempotency_key=manifest_id)
            if persisted:
                record_id, payload = persisted
                self.handoffs[record_id] = PullRequestHandoff(**payload)
                self.by_manifest[key] = record_id
                return payload

        manifest = self.delivery_manager.get_manifest(manifest_id, tenant_id)
        review = self.delivery_manager.get_review(review_id, tenant_id)
        if review["manifest_id"] != manifest_id:
            raise PermissionError("review does not approve this manifest")
        if review["status"] != "approved_for_merge":
            raise PermissionError("independent review must approve before PR handoff")
        if review["quality_gate_status"] != "passed" or not review["quality_evidence_id"]:
            raise PermissionError("a passed quality evidence record is required")
        evidence = self.quality_manager.get_evidence(
            review["quality_evidence_id"], tenant_id)
        if evidence["workspace_id"] != manifest["workspace_id"]:
            raise PermissionError("quality evidence belongs to another workspace")
        if evidence["gate_status"] != "passed":
            raise PermissionError("quality gate is not passed")
        if manifest["repository_id"] != repository:
            raise PermissionError("manifest repository does not match requested repository")
        if manifest["status"] != "approved_for_merge":
            raise PermissionError("manifest is not approved for external handoff")

        head = manifest["branch"]
        # The local LAB-005F snapshot must still identify the exact pushed commit.
        remote_head_sha = self.provider.resolve_ref(repository, head)
        if remote_head_sha != manifest["head_commit"]:
            raise RuntimeError("remote head SHA differs from reviewed manifest; regenerate evidence")
        base_sha = self.provider.resolve_ref(repository, base_branch)
        comparison = self.provider.compare(repository, base_branch, head)
        if comparison.get("too_large"):
            raise RuntimeError("Git provider compare result is incomplete")
        if comparison.get("status") != "ahead" or comparison.get("ahead_by", 0) < 1:
            raise RuntimeError("base/head comparison is not in an acceptable state")
        if comparison.get("behind_by", 0) != 0:
            raise RuntimeError("base branch advanced beyond the reviewed base; rebase and re-review")
        compare_head = comparison.get("head_sha") or comparison.get("head_commit_sha")
        if compare_head and compare_head != remote_head_sha:
            raise RuntimeError("compare endpoint head SHA mismatch")
        if comparison.get("base_sha") and comparison["base_sha"] != base_sha:
            raise RuntimeError("base branch changed during PR preflight")

        body = "\n".join([
            "## Summary",
            summary.strip() or "See the linked delivery manifest and review evidence.",
            "",
            "## Delivery evidence",
            f"- Manifest: `{manifest_id}`",
            f"- Change set SHA-256: `{manifest['change_set_sha256']}`",
            f"- Diff SHA-256: `{manifest['diff_sha256']}`",
            f"- Base commit: `{manifest['base_commit']}`",
            f"- Reviewed head commit: `{manifest['head_commit']}`",
            f"- Quality evidence: `{review['quality_evidence_id']}` (passed)",
            f"- Independent review: `{review_id}` (approved)",
            "",
            "## Safety",
            "- Draft PR only. No merge, auto-merge, release, or deployment is performed.",
            "- Any new commit or changed diff requires a fresh manifest, test evidence, and review.",
        ])
        pr = self.provider.create_pull_request(
            repository=repository, title=title, body=body,
            head=head, base=base_branch, draft=True,
        )
        if not isinstance(pr, dict) or not isinstance(pr.get("number"), int) or not pr.get("url"):
            raise RuntimeError("Git provider returned an invalid pull request response")
        handoff = PullRequestHandoff(
            handoff_id=uuid.uuid4().hex,
            manifest_id=manifest_id,
            tenant_id=tenant_id,
            repository=repository,
            head_branch=head,
            base_branch=base_branch,
            expected_head_sha=manifest["head_commit"],
            base_sha=base_sha,
            change_set_sha256=manifest["change_set_sha256"],
            quality_evidence_id=review["quality_evidence_id"],
            review_id=review_id,
            status="draft_pr_created",
            created_at=_now(),
            pr_number=pr["number"],
            pr_url=pr["url"],
            provider_head_sha=remote_head_sha,
        )
        self.handoffs[handoff.handoff_id] = handoff
        self.by_manifest[key] = handoff.handoff_id
        payload = asdict(handoff)
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="github_handoff",
                record_id=handoff.handoff_id, payload=payload,
                idempotency_key=manifest_id)
        return payload

    def get_handoff(self, handoff_id: str, tenant_id: str) -> dict:
        handoff = self.handoffs.get(handoff_id)
        if handoff is None and self.state_store is not None:
            try:
                payload = self.state_store.get(
                    tenant_id=tenant_id, namespace="github_handoff",
                    record_id=handoff_id)
                handoff = PullRequestHandoff(**payload)
                self.handoffs[handoff_id] = handoff
                self.by_manifest[(tenant_id, handoff.manifest_id)] = handoff_id
            except KeyError:
                handoff = None
        if handoff is None or handoff.tenant_id != tenant_id:
            raise PermissionError("PR handoff is not available to this tenant")
        return asdict(handoff)
