"""LAB-005I-03B-03B2E: SoftwareRun PR lifecycle synchronization.

Correlates verified GitHub PR/CI events to tenant-scoped publications, syncs
live provider state and evaluates readiness. It never merges, pushes or deploys.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

from lab_app.agent.github_pr_policy import evaluate_pr_readiness

REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


class SoftwareRunPRLifecycle:
    def __init__(self, *, delivery, sync_manager, state_store,
                 required_statuses_resolver=None):
        if not callable(getattr(delivery, "get_integration", None)):
            raise ValueError("delivery service must provide get_integration")
        if not callable(getattr(sync_manager, "sync", None)):
            raise ValueError("PR sync manager must provide sync")
        if not callable(getattr(state_store, "put", None)):
            raise ValueError("tenant state store is required")
        self.delivery = delivery
        self.sync_manager = sync_manager
        self.state_store = state_store
        self.required_statuses_resolver = required_statuses_resolver or (lambda **_: [])

    @staticmethod
    def _publication(integration):
        publication = integration.get("publication")
        if not isinstance(publication, dict):
            raise RuntimeError("SoftwareRun has no persisted GitHub publication")
        if publication.get("provider") != "github" or publication.get("status") != "pull_request_open":
            raise PermissionError("SoftwareRun publication is not ready for PR synchronization")
        result = publication.get("result_json") or {}
        if isinstance(result, str):
            import json
            try:
                result = json.loads(result)
            except json.JSONDecodeError as exc:
                raise RuntimeError("publication receipt is invalid") from exc
        if not isinstance(result, dict):
            raise RuntimeError("publication receipt is invalid")
        repository = result.get("repository")
        pr_number = publication.get("pull_request_number")
        head_sha = publication.get("commit_sha")
        base_branch = result.get("base_branch")
        if (not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository)
                or not isinstance(pr_number, int) or pr_number < 1
                or not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha)
                or not isinstance(base_branch, str) or not base_branch.strip()):
            raise RuntimeError("publication receipt is missing trusted PR identity")
        return publication, result, repository, pr_number, head_sha, base_branch

    def sync_run(self, *, tenant_id: str, run_id: str) -> dict:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id is required")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id is required")
        integration = self.delivery.get_integration(tenant_id=tenant_id, run_id=run_id)
        publication, result, repository, pr_number, expected_sha, base_branch = self._publication(integration)
        snapshot = self.sync_manager.sync(
            tenant_id=tenant_id, repository=repository, pr_number=pr_number,
            expected_head_sha=expected_sha)
        provider = self.sync_manager.provider
        reviews = provider.list_reviews(repository, pr_number)
        protection = None
        protection_error = None
        try:
            protection = provider.get_branch_protection(repository, base_branch)
        except Exception as exc:
            protection_error = type(exc).__name__
        required = self.required_statuses_resolver(
            tenant_id=tenant_id, repository=repository, base_branch=base_branch)
        if not isinstance(required, (list, tuple)) or any(
                not isinstance(x, str) or not x.strip() for x in required):
            raise ValueError("required status configuration is invalid")
        readiness = evaluate_pr_readiness(
            snapshot=snapshot, branch_protection=protection,
            reviews=reviews, required_statuses=list(required))
        payload = {
            "tenant_id": tenant_id, "run_id": run_id,
            "publication_id": publication["publication_id"],
            "repository": repository, "pr_number": pr_number,
            "pr_url": publication.get("pull_request_url"),
            "expected_head_sha": expected_sha,
            "observed_head_sha": snapshot.get("head_sha"),
            "snapshot": snapshot, "readiness": readiness,
            "state": readiness["state"],
            "protection_error": protection_error,
            "synced_at": datetime.now(timezone.utc).isoformat(),
            "automatic_merge_permitted": False,
        }
        self.state_store.put(
            tenant_id=tenant_id, namespace="software_run_pr_lifecycle",
            record_id=run_id, payload=payload)
        return payload

    def sync_webhook_event(self, event: dict) -> dict:
        """Resolve a verified webhook to its own publication using tenant scope."""
        if not isinstance(event, dict):
            raise ValueError("webhook event must be an object")
        if event.get("event_name") == "issue_comment" and event.get("is_pull_request") is not True:
            return {"ignored": True, "reason": "issue_comment_is_not_a_pull_request"}
        tenant_id = event.get("tenant_id")
        repository = event.get("repository")
        pr_number = event.get("pr_number")
        head_sha = event.get("head_sha")
        if (not isinstance(tenant_id, str) or not tenant_id.strip()
                or not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository)):
            raise PermissionError("verified tenant and repository mapping is required")
        if pr_number is not None and (not isinstance(pr_number, int) or pr_number < 1):
            raise ValueError("webhook PR number is invalid")
        if head_sha and (not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha)):
            raise ValueError("webhook head SHA is invalid")
        if pr_number is None and not head_sha:
            raise RuntimeError("webhook does not identify a PR or publication commit")
        with self.delivery.store._connect() as conn:
            if pr_number is not None:
                row = conn.execute("""
                    SELECT run_id FROM software_run_publications
                    WHERE tenant_id=%s AND provider='github'
                      AND pull_request_number=%s AND result_json->>'repository'=%s
                """, (tenant_id, pr_number, repository)).fetchone()
            else:
                row = conn.execute("""
                    SELECT run_id FROM software_run_publications
                    WHERE tenant_id=%s AND provider='github'
                      AND commit_sha=%s AND result_json->>'repository'=%s
                """, (tenant_id, head_sha, repository)).fetchone()
        if row is None:
            raise RuntimeError("webhook does not match a tenant-scoped SoftwareRun publication")
        return self.sync_run(tenant_id=tenant_id, run_id=row["run_id"])

    def webhook_handlers(self) -> dict:
        """Handlers suitable for GitHubWebhookDispatcher after verified ingress."""
        events = (
            "pull_request", "pull_request_review", "pull_request_review_comment",
            "pull_request_review_thread", "check_run", "check_suite", "status",
            "issue_comment",
        )
        return {name: self.sync_webhook_event for name in events}

    def get(self, *, tenant_id: str, run_id: str) -> dict:
        return self.state_store.get(
            tenant_id=tenant_id, namespace="software_run_pr_lifecycle",
            record_id=run_id)
