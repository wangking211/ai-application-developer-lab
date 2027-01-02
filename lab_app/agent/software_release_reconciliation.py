"""LAB-005I-03B-03B2H3C: read-only GitHub Release reconciliation."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


class SoftwareReleaseReconciliationService:
    """Reconcile durable publication claims against GitHub without mutating GitHub.

    Missing remote state is reported as retryable; conflicting or disappeared
    published state is reported as blocked/drifted. This service never creates,
    updates, moves or deletes tags/releases.
    """

    NAMESPACE = "software_release_reconciliations"

    def __init__(self, *, publisher, state_store, release_provider):
        if not callable(getattr(publisher, "get_publication", None)):
            raise ValueError("release publisher is required")
        if not callable(getattr(state_store, "get", None)) or not callable(
                getattr(state_store, "claim_once", None)):
            raise ValueError("durable state store is required")
        if not callable(getattr(release_provider, "get_tag_ref", None)) or not callable(
                getattr(release_provider, "get_release_by_tag", None)):
            raise ValueError("read-capable GitHub Release provider is required")
        self.publisher = publisher
        self.state_store = state_store
        self.release_provider = release_provider

    def reconcile(self, *, tenant_id: str, operation_id: str,
                  requested_by: str = "") -> dict:
        if not isinstance(tenant_id, str) or not tenant_id.strip() or len(tenant_id) > 256:
            raise ValueError("tenant_id must be non-empty text up to 256 characters")
        if not isinstance(operation_id, str) or not operation_id.strip() or len(operation_id) > 256:
            raise ValueError("operation_id must be non-empty text up to 256 characters")
        tenant_id = tenant_id.strip()
        operation_id = operation_id.strip()
        operation = self.state_store.get(
            tenant_id=tenant_id,
            namespace=self.publisher.OPERATION_NAMESPACE,
            record_id=operation_id)
        repository = operation.get("repository")
        tag_name = operation.get("tag_name")
        target_sha = operation.get("target_commit_sha")
        if not all(isinstance(x, str) and x.strip() for x in (repository, tag_name, target_sha)):
            raise RuntimeError("durable publication operation is incomplete")
        if len(target_sha) != 40 or any(ch not in "0123456789abcdef" for ch in target_sha):
            raise RuntimeError("durable publication target SHA is invalid")

        try:
            published_event = self.state_store.get(
                tenant_id=tenant_id, namespace=self.publisher.EVENT_NAMESPACE,
                record_id=f"{operation_id}:published")
            was_published = published_event.get("payload", {}).get("status") == "published"
        except KeyError:
            published_event = None
            was_published = False

        tag = self.release_provider.get_tag_ref(repository, tag_name)
        release = self.release_provider.get_release_by_tag(repository, tag_name)
        if tag is None:
            if was_published:
                status = "drifted"
                reason = "published tag is missing"
            elif release is not None:
                status = "blocked"
                reason = "a GitHub Release exists without its required tag; operator investigation is required"
            else:
                status = "tag_missing"
                reason = "tag is not present; explicit publisher retry is required"
        elif (tag.get("ref") != f"refs/tags/{tag_name}"
              or tag.get("object_type") != "commit"
              or tag.get("object_sha") != target_sha):
            status = "drifted" if was_published else "blocked"
            reason = "remote tag does not point to the approved merge commit"
        elif release is None:
            status = "drifted" if was_published else "release_missing"
            reason = "published GitHub Release is missing" if was_published else "tag is ready; explicit publisher retry is required to create the release"
        elif (release.get("tag_name") != tag_name or release.get("draft") is not False
              or release.get("prerelease") is not operation.get("prerelease")
              or type(release.get("id")) is not int
              or not isinstance(release.get("html_url"), str)
              or not release["html_url"].startswith("https://github.com/")):
            status = "drifted" if was_published else "blocked"
            reason = "remote GitHub Release metadata conflicts with the approved operation"
        else:
            status = "published"
            reason = "remote tag and GitHub Release match the approved publication operation"

        snapshot = {
            "schema_version": 1,
            "tenant_id": tenant_id,
            "operation_id": operation_id,
            "status": status,
            "reason": reason,
            "repository": repository,
            "tag_name": tag_name,
            "target_commit_sha": target_sha,
            "observed_tag": tag,
            "observed_release": release,
            "was_previously_published": was_published,
            "checked_by": requested_by.strip() if isinstance(requested_by, str) else "",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        fingerprint = hashlib.sha256(_canonical({
            key: value for key, value in snapshot.items() if key != "checked_at"
        }).encode("utf-8")).hexdigest()
        reconciliation_id = "rr-" + fingerprint[:32]
        record = {**snapshot, "reconciliation_id": reconciliation_id}
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.NAMESPACE,
            record_id=reconciliation_id, payload=record,
            idempotency_key="operation-" + operation_id + "-" + fingerprint)
        if not claimed:
            record = existing

        # Recover a lost local completion receipt only when the remote state is
        # fully consistent. Never mutate GitHub from reconciliation.
        if status == "published" and not was_published:
            result = {
                "schema_version": 1,
                "status": "published",
                "operation_id": operation_id,
                "tenant_id": tenant_id,
                "candidate_id": operation.get("candidate_id"),
                "repository": repository,
                "version": operation.get("version"),
                "channel": operation.get("channel"),
                "tag_name": tag_name,
                "target_commit_sha": target_sha,
                "release_id": release["id"],
                "release_url": release["html_url"],
                "prerelease": release["prerelease"],
                "approval_sha256": operation.get("approval_sha256"),
                "published_by": operation.get("requested_by"),
                "published_at": datetime.now(timezone.utc).isoformat(),
                "recovered_by_reconciliation": True,
            }
            self.publisher._event(
                tenant_id=tenant_id, operation_id=operation_id,
                phase="published", payload=result)
            record["publication_receipt_recovered"] = True
        return record

    def get_reconciliation(self, *, tenant_id: str,
                           reconciliation_id: str) -> dict:
        return self.state_store.get(
            tenant_id=tenant_id,
            namespace=self.NAMESPACE,
            record_id=reconciliation_id)
