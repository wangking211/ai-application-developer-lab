"""LAB-005I-03B-03B2G: independently approved, SHA-pinned GitHub PR merge.

This is the only application service allowed to invoke the dedicated merge
adapter. It never pushes commits, dismisses reviews, deploys or releases.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import re

SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _now():
    return datetime.now(timezone.utc).isoformat()


class SoftwareRunPRMergeService:
    def __init__(self, *, delivery, pr_lifecycle, state_store,
                 merge_provider, read_provider=None):
        if not callable(getattr(delivery, "get_integration", None)):
            raise ValueError("SoftwareRun delivery service is required")
        if not callable(getattr(pr_lifecycle, "sync_run", None)):
            raise ValueError("PR lifecycle synchronizer is required")
        if not callable(getattr(state_store, "claim_once", None)):
            raise ValueError("atomic state-store claim_once support is required")
        if not callable(getattr(merge_provider, "merge_pull_request", None)):
            raise ValueError("dedicated GitHub merge provider is required")
        provider = read_provider or getattr(
            getattr(pr_lifecycle, "sync_manager", None), "provider", None)
        if not callable(getattr(provider, "fetch_pr", None)):
            raise ValueError("GitHub read provider is required for merge reconciliation")
        self.delivery = delivery
        self.pr_lifecycle = pr_lifecycle
        self.state_store = state_store
        self.merge_provider = merge_provider
        self.read_provider = provider

    @staticmethod
    def _actor(reviewer, tenant_id):
        if not isinstance(reviewer, dict):
            raise PermissionError("trusted merge approver context is required")
        actor = reviewer.get("user_id") or reviewer.get("sub")
        if not isinstance(actor, str) or not actor.strip():
            raise PermissionError("merge approver identity is required")
        roles = reviewer.get("roles") or []
        if not isinstance(roles, (list, tuple, set)):
            raise PermissionError("merge approver roles are invalid")
        platform_admin = reviewer.get("is_platform_admin") is True
        if not platform_admin and not (
                reviewer.get("tenant_id") == tenant_id
                or isinstance(reviewer.get("tenant_ids"), (list, tuple, set))
                and tenant_id in reviewer["tenant_ids"]):
            raise PermissionError("merge approver is not authorized for this tenant")
        if not platform_admin and not set(roles).intersection(
                {"merge_approver", "platform_admin"}):
            raise PermissionError("a distinct merge_approver role is required")
        return actor.strip()

    @staticmethod
    def _operation_id(tenant_id, run_id, head_sha, merge_method):
        raw = "|".join((tenant_id, run_id, head_sha, merge_method))
        return sha256(raw.encode("utf-8")).hexdigest()

    def _save(self, tenant_id, record):
        self.state_store.put(
            tenant_id=tenant_id, namespace="software_run_pr_merge_operations",
            record_id=record["merge_id"], payload=record)
        return record

    def _mark_database_merged(self, *, tenant_id, run_id, actor_id,
                              repository, pr_number, head_sha, merge_sha,
                              merge_method, merge_id, reason):
        store = self.delivery.store
        with store._connect() as conn:
            with conn.transaction():
                run = conn.execute("""
                    SELECT requester_id FROM software_runs
                    WHERE tenant_id=%s AND run_id=%s FOR UPDATE
                """, (tenant_id, run_id)).fetchone()
                if run is None:
                    raise KeyError("SoftwareRun not found while recording merge")
                publication = conn.execute("""
                    SELECT status,result_json FROM software_run_publications
                    WHERE tenant_id=%s AND run_id=%s AND provider='github'
                      AND pull_request_number=%s AND commit_sha=%s FOR UPDATE
                """, (tenant_id, run_id, pr_number, head_sha)).fetchone()
                if publication is None:
                    raise RuntimeError("persisted GitHub publication no longer matches the approved PR head")
                current_result = publication["result_json"] or {}
                if publication["status"] == "merged":
                    if current_result.get("merge_commit_sha") != merge_sha:
                        raise RuntimeError("persisted merge receipt conflicts with GitHub")
                elif publication["status"] == "pull_request_open":
                    changed = conn.execute("""
                        UPDATE software_run_publications
                        SET status='merged',
                            result_json=COALESCE(result_json,'{}'::jsonb) || %s::jsonb,
                            updated_at=now()
                        WHERE tenant_id=%s AND run_id=%s AND provider='github'
                          AND pull_request_number=%s AND commit_sha=%s
                          AND status='pull_request_open'
                    """, (json.dumps({
                        "merged": True, "merge_commit_sha": merge_sha,
                        "merged_head_sha": head_sha, "merge_method": merge_method,
                        "merged_by": actor_id, "merge_operation_id": merge_id,
                    }), tenant_id, run_id, pr_number, head_sha))
                    if changed.rowcount != 1:
                        raise RuntimeError("GitHub publication merge state changed concurrently")
                else:
                    raise RuntimeError("GitHub publication is not in a mergeable persisted state")
                conn.execute("""
                    UPDATE software_run_integrations
                    SET status='merged',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s AND status='pull_request_open'
                """, (tenant_id, run_id))
                conn.execute("""
                    UPDATE software_runs SET status='merged',updated_at=now()
                    WHERE tenant_id=%s AND run_id=%s
                      AND status IN ('pull_request_open','approved_for_publish')
                """, (tenant_id, run_id))
                conn.execute("""
                    INSERT INTO github_delivery_audit
                    (tenant_id,delivery_id,action,actor_id,reason,details)
                    SELECT %s,%s,'pull_request_merged',%s,%s,%s::jsonb
                    WHERE NOT EXISTS (
                        SELECT 1 FROM github_delivery_audit
                        WHERE tenant_id=%s AND delivery_id=%s
                          AND action='pull_request_merged')
                """, (tenant_id, merge_id, actor_id, reason, json.dumps({
                    "merge_id": merge_id, "run_id": run_id, "repository": repository,
                    "pr_number": pr_number, "head_sha": head_sha,
                    "merge_commit_sha": merge_sha, "merge_method": merge_method,
                }), tenant_id, merge_id))

    def approve_and_merge(self, *, tenant_id: str, run_id: str,
                          reviewer: dict, confirm_merge: bool,
                          reason: str, merge_method: str = "squash") -> dict:
        if confirm_merge is not True:
            raise ValueError("explicit merge confirmation is required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("a non-empty merge approval reason up to 1000 characters is required")
        if merge_method not in {"squash", "merge", "rebase"}:
            raise ValueError("unsupported merge method")
        actor_id = self._actor(reviewer, tenant_id)
        integration = self.delivery.get_integration(
            tenant_id=tenant_id, run_id=run_id)
        publication = integration.get("publication")
        review = integration.get("review")
        if not isinstance(publication, dict) or publication.get("provider") != "github":
            raise PermissionError("SoftwareRun has no GitHub publication")
        if publication.get("status") != "pull_request_open":
            raise PermissionError("only an open, published GitHub PR can be merged")
        if integration.get("status") != "pull_request_open":
            raise PermissionError("SoftwareRun integration is not in the published PR state")
        if not isinstance(review, dict) or review.get("decision") != "approved":
            raise PermissionError("independent SoftwareRun code review approval is required")
        code_reviewer_id = review.get("reviewer_id")
        if not isinstance(code_reviewer_id, str) or not code_reviewer_id.strip():
            raise RuntimeError("independent code reviewer identity is missing")
        if actor_id == code_reviewer_id:
            raise PermissionError("merge approver must be different from the code reviewer")
        requester_id = integration.get("requester_id")
        if not isinstance(requester_id, str) or not requester_id.strip():
            raise RuntimeError("SoftwareRun requester identity is missing")
        if actor_id == requester_id:
            raise PermissionError("SoftwareRun requester cannot approve the merge")

        # Recompute every readiness gate immediately before merge.
        lifecycle = self.pr_lifecycle.sync_run(
            tenant_id=tenant_id, run_id=run_id)
        readiness = lifecycle.get("readiness") or {}
        if readiness.get("ready_for_human_approval") is not True:
            raise PermissionError("PR readiness is blocked: " + "; ".join(
                readiness.get("reasons") or ["readiness evidence is unavailable"]))
        snapshot = lifecycle.get("snapshot") or {}
        head_sha = snapshot.get("head_sha")
        repository = lifecycle.get("repository")
        pr_number = lifecycle.get("pr_number")
        base_branch = snapshot.get("base_branch")
        head_branch = snapshot.get("head_branch")
        publication_receipt = publication.get("result_json") or {}
        if isinstance(publication_receipt, str):
            try:
                publication_receipt = json.loads(publication_receipt)
            except json.JSONDecodeError as exc:
                raise RuntimeError("persisted publication receipt is invalid") from exc
        if not isinstance(publication_receipt, dict):
            raise RuntimeError("persisted publication receipt is invalid")
        trusted_base_branch = publication_receipt.get("base_branch")
        trusted_head_branch = publication.get("branch_name")
        if (not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha)
                or not isinstance(repository, str)
                or type(pr_number) is not int or pr_number < 1
                or not isinstance(base_branch, str) or not base_branch
                or not isinstance(head_branch, str) or not head_branch
                or base_branch != trusted_base_branch
                or head_branch != trusted_head_branch
                or publication.get("commit_sha") != head_sha):
            raise RuntimeError("fresh PR merge identity differs from the trusted publication receipt")
        if (snapshot.get("head_matches_reviewed_manifest") is not True
                or lifecycle.get("observed_head_sha") != head_sha):
            raise PermissionError("PR head does not match the approved publication manifest")

        operation_id = self._operation_id(
            tenant_id, run_id, head_sha, merge_method)
        idempotency_key = "github-pr-merge:" + operation_id
        record = {
            "merge_id": operation_id, "tenant_id": tenant_id,
            "run_id": run_id, "repository": repository,
            "pr_number": pr_number, "head_sha": head_sha,
            "base_branch": base_branch, "merge_method": merge_method,
            "approver_id": actor_id, "approval_reason": reason.strip(),
            "status": "merge_pending", "created_at": _now(),
            "merge_commit_sha": None, "error_code": None,
        }
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace="software_run_pr_merge_operations",
            record_id=operation_id, payload=record,
            idempotency_key=idempotency_key)
        if not claimed:
            if existing.get("status") == "merged":
                return existing
            if existing.get("status") not in ("blocked", "not_merged_requires_new_approval"):
                raise RuntimeError(
                    "a merge operation already exists for this PR head; reconcile it before retrying")
            # Reconciliation established that no merge occurred. This explicit
            # new API invocation is a fresh human approval, not an automatic retry.
            record = dict(existing)
            record.update(
                approver_id=actor_id, approval_reason=reason.strip(),
                status="merge_pending", error_code=None,
                reapproved_at=_now(), updated_at=_now())
            self._save(tenant_id, record)

        # Re-read the PR after the readiness snapshot to close the sync/merge race.
        try:
            pr = self.read_provider.fetch_pr(repository, pr_number)
            head = pr.get("head") or {}
            base = pr.get("base") or {}
            if (pr.get("state") != "open" or pr.get("merged") is True
                    or pr.get("draft") is True or pr.get("mergeable") is not True
                    or not isinstance(head, dict) or head.get("sha") != head_sha
                    or head.get("ref") != head_branch
                    or not isinstance(base, dict) or base.get("ref") != base_branch
                    or not isinstance(head.get("repo"), dict)
                    or head["repo"].get("full_name") != repository
                    or not isinstance(base.get("repo"), dict)
                    or base["repo"].get("full_name") != repository):
                record.update(status="blocked", error_code="live_pr_precondition_changed",
                              updated_at=_now())
                self._save(tenant_id, record)
                raise PermissionError(
                    "live PR state, mergeability, head SHA or base branch changed after readiness sync")
        except PermissionError:
            raise
        except Exception as exc:
            record.update(status="needs_reconciliation",
                          error_code=type(exc).__name__, updated_at=_now())
            self._save(tenant_id, record)
            raise RuntimeError(
                "could not verify the live PR immediately before merge; reconcile before retrying") from exc

        record.update(status="merge_requested", updated_at=_now())
        self._save(tenant_id, record)
        try:
            result = self.merge_provider.merge_pull_request(
                repository, pr_number, expected_head_sha=head_sha,
                merge_method=merge_method)
            merge_sha = result.get("merge_commit_sha")
            if result.get("merged") is not True or not isinstance(merge_sha, str) or not SHA_RE.fullmatch(merge_sha):
                raise RuntimeError("GitHub did not return a verifiable merge receipt")
            self._mark_database_merged(
                tenant_id=tenant_id, run_id=run_id, actor_id=actor_id,
                repository=repository, pr_number=pr_number,
                head_sha=head_sha, merge_sha=merge_sha,
                merge_method=merge_method, merge_id=operation_id,
                reason=reason.strip())
            record.update(status="merged", merge_commit_sha=merge_sha,
                          merged_at=_now(), provider_result=result,
                          updated_at=_now())
            return self._save(tenant_id, record)
        except Exception as exc:
            record.update(status="needs_reconciliation",
                          error_code=type(exc).__name__, updated_at=_now())
            self._save(tenant_id, record)
            raise RuntimeError(
                "GitHub merge outcome may be ambiguous; reconcile the PR before any retry") from exc

    def reconcile(self, *, tenant_id: str, run_id: str,
                  merge_id: str, reviewer: dict) -> dict:
        actor_id = self._actor(reviewer, tenant_id)
        record = self.state_store.get(
            tenant_id=tenant_id, namespace="software_run_pr_merge_operations",
            record_id=merge_id)
        if record.get("run_id") != run_id or record.get("tenant_id") != tenant_id:
            raise PermissionError("merge operation does not belong to this tenant and SoftwareRun")
        if record.get("status") == "merged":
            return record
        if record.get("status") not in (
                "merge_pending", "merge_requested", "needs_reconciliation", "blocked"):
            raise ValueError("merge operation is not eligible for reconciliation")
        pr = self.read_provider.fetch_pr(record["repository"], record["pr_number"])
        if pr.get("merged") is True:
            merge_sha = pr.get("merge_commit_sha")
            if not isinstance(merge_sha, str) or not SHA_RE.fullmatch(merge_sha):
                raise RuntimeError("GitHub reports merged but no verifiable merge commit SHA is available")
            self._mark_database_merged(
                tenant_id=tenant_id, run_id=run_id, actor_id=actor_id,
                repository=record["repository"], pr_number=record["pr_number"],
                head_sha=record["head_sha"], merge_sha=merge_sha,
                merge_method=record["merge_method"], merge_id=merge_id,
                reason="Operator reconciliation confirmed the GitHub merge.")
            record.update(status="merged", merge_commit_sha=merge_sha,
                          reconciled_by=actor_id, reconciled_at=_now(),
                          updated_at=_now())
        else:
            record.update(status="not_merged_requires_new_approval",
                          reconciled_by=actor_id, reconciled_at=_now(),
                          observed_pr_state=pr.get("state"),
                          observed_head_sha=(pr.get("head") or {}).get("sha"),
                          updated_at=_now())
        return self._save(tenant_id, record)
