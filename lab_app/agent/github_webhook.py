"""LAB-005H: secure GitHub webhook ingress and durable deduplicated event queue.

This module verifies signatures and stores a minimal event envelope. It does not
execute business actions or trust payload-supplied tenant/role identities.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import re
import uuid


MAX_WEBHOOK_BYTES = 1024 * 1024
ALLOWED_EVENTS = {
    "pull_request", "pull_request_review", "pull_request_review_comment",
    "pull_request_review_thread", "check_run", "check_suite", "status",
    "issue_comment",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GitHubWebhookIngress:
    def __init__(self, *, webhook_secret: str, state_store, tenant_resolver):
        if not isinstance(webhook_secret, str) or len(webhook_secret) < 32:
            raise ValueError("webhook secret must contain at least 32 characters")
        if not callable(tenant_resolver):
            raise ValueError("tenant_resolver must be callable")
        self._secret = webhook_secret.encode("utf-8")
        self.state_store = state_store
        self.tenant_resolver = tenant_resolver

    def accept(self, *, raw_body: bytes, signature_header: str,
               delivery_id: str, event_name: str) -> dict:
        if not isinstance(raw_body, bytes) or not raw_body:
            raise ValueError("raw webhook body is required")
        if len(raw_body) > MAX_WEBHOOK_BYTES:
            raise ValueError("webhook body exceeds size limit")
        if not isinstance(signature_header, str) or not re.fullmatch(
            r"sha256=[0-9a-f]{64}", signature_header
        ):
            raise PermissionError("invalid GitHub webhook signature header")
        expected = "sha256=" + hmac.new(
            self._secret, raw_body, sha256).hexdigest()
        if not hmac.compare_digest(expected, signature_header):
            raise PermissionError("GitHub webhook signature verification failed")
        try:
            parsed_id = uuid.UUID(delivery_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("X-GitHub-Delivery must be a UUID") from exc
        if str(parsed_id) != delivery_id.lower():
            raise ValueError("X-GitHub-Delivery must use canonical UUID format")
        if event_name not in ALLOWED_EVENTS:
            raise ValueError("GitHub event type is not allowed")
        try:
            payload = json.loads(raw_body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("webhook body must be valid JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError("webhook payload must be an object")
        repo_obj = payload.get("repository") or {}
        repository = repo_obj.get("full_name") if isinstance(repo_obj, dict) else None
        if not isinstance(repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository
        ):
            raise ValueError("webhook payload repository is invalid")
        tenant_id = self.tenant_resolver(repository)
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise PermissionError("webhook repository is not mapped to a tenant")
        pr = payload.get("pull_request") or {}
        if not isinstance(pr, dict):
            pr = {}
        head = pr.get("head") or {}
        if not isinstance(head, dict):
            head = {}
        check_run = payload.get("check_run") or {}
        check_suite = payload.get("check_suite") or {}
        if not isinstance(check_run, dict):
            check_run = {}
        if not isinstance(check_suite, dict):
            check_suite = {}
        check_prs = check_run.get("pull_requests") or check_suite.get("pull_requests") or []
        issue = payload.get("issue") or {}
        if not isinstance(issue, dict):
            issue = {}
        pr_number = payload.get("number") or pr.get("number") or (
            issue.get("number") if isinstance(issue.get("pull_request"), dict) else None)
        if pr_number is None and check_prs and isinstance(check_prs, list):
            first = check_prs[0]
            if isinstance(first, dict):
                pr_number = first.get("number")
        raw_head_sha = (head.get("sha") or check_run.get("head_sha")
                        or check_suite.get("head_sha") or payload.get("sha") or "")
        if raw_head_sha and (not isinstance(raw_head_sha, str)
                             or not re.fullmatch(r"[0-9a-f]{40}", raw_head_sha)):
            raise ValueError("webhook commit SHA is invalid")
        if pr_number is not None and (type(pr_number) is not int or pr_number < 1):
            raise ValueError("webhook PR number is invalid")
        sender = payload.get("sender") or {}
        envelope = {
            "delivery_id": delivery_id,
            "tenant_id": tenant_id,
            "event_name": event_name,
            "action": str(payload.get("action") or ""),
            "repository": repository,
            "sender_login": str(sender.get("login") or "") if isinstance(sender, dict) else "",
            "pr_number": pr_number,
            "head_sha": raw_head_sha,
            "is_pull_request": bool(issue.get("pull_request")) or bool(pr),
            "payload_sha256": sha256(raw_body).hexdigest(),
            "received_at": _now(),
            "status": "queued",
        }
        existing = self.state_store.get_by_idempotency_key(
            tenant_id=tenant_id, namespace="github_webhook_events",
            idempotency_key=delivery_id)
        if existing:
            record_id, stored = existing
            if stored.get("payload_sha256") != envelope["payload_sha256"]:
                raise PermissionError("delivery ID was replayed with a different payload")
            return {"accepted": True, "duplicate": True, "record_id": record_id}
        self.state_store.put(
            tenant_id=tenant_id, namespace="github_webhook_events",
            record_id=delivery_id, payload=envelope,
            idempotency_key=delivery_id)
        return {"accepted": True, "duplicate": False, "record_id": delivery_id}
