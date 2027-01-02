"""LAB-005I-03B-03B2H3B: durable GitHub Release publication orchestration."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _text(value, name: str, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{name} must be non-empty text up to {limit} characters")
    return value.strip()


class SoftwareReleasePublisher:
    """Publish only an independently approved, verified immutable candidate.

    The durable operation claim is written before any GitHub mutation. Progress
    is append-only, so a retry can reconcile remote tag/release state without
    overwriting evidence or moving an existing tag.
    """

    OPERATION_NAMESPACE = "software_release_publications"
    EVENT_NAMESPACE = "software_release_publication_events"

    def __init__(self, *, candidate_service, governance_service, state_store,
                 release_provider):
        for obj, method, label in (
            (candidate_service, "get_candidate", "candidate_service"),
            (governance_service, "get_approval", "governance_service"),
            (governance_service, "get_verification", "governance_service.get_verification"),
            (state_store, "claim_once", "state_store.claim_once"),
            (state_store, "get", "state_store.get"),
            (state_store, "list", "state_store.list"),
            (state_store, "acquire_lease", "state_store.acquire_lease"),
            (state_store, "renew_lease", "state_store.renew_lease"),
            (state_store, "release_lease", "state_store.release_lease"),
            (release_provider, "get_tag_ref", "release_provider.get_tag_ref"),
            (release_provider, "get_release_by_tag", "release_provider.get_release_by_tag"),
            (release_provider, "create_tag_ref", "release_provider.create_tag_ref"),
            (release_provider, "create_release", "release_provider.create_release"),
        ):
            if not callable(getattr(obj, method, None)):
                raise ValueError(f"{label} with {method} is required")
        self.candidate_service = candidate_service
        self.governance_service = governance_service
        self.state_store = state_store
        self.release_provider = release_provider

    def _event(self, *, tenant_id: str, operation_id: str, phase: str,
               payload: dict) -> dict:
        event_id = f"{operation_id}:{phase}"
        record = {
            "schema_version": 1,
            "tenant_id": tenant_id,
            "operation_id": operation_id,
            "phase": phase,
            "payload": payload,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.EVENT_NAMESPACE,
            record_id=event_id, payload=record,
            idempotency_key=event_id)
        if not claimed and existing.get("payload") != payload:
            raise RuntimeError("immutable publication event conflicts with prior evidence")
        return existing if not claimed else record

    def get_publication(self, *, tenant_id: str, operation_id: str) -> dict:
        tenant_id = _text(tenant_id, "tenant_id", 256)
        operation_id = _text(operation_id, "operation_id", 256)
        operation = self.state_store.get(
            tenant_id=tenant_id, namespace=self.OPERATION_NAMESPACE,
            record_id=operation_id)
        phase_status = {
            "tag-verified": "tag_verified",
            "release-verified": "release_verified",
            "published": "published",
            "tag-conflict": "blocked",
            "release-conflict": "blocked",
            "needs-reconciliation": "needs_reconciliation",
            "provider-rejected": "provider_rejected",
        }
        observed = []
        for phase, status in phase_status.items():
            try:
                event = self.state_store.get(
                    tenant_id=tenant_id, namespace=self.EVENT_NAMESPACE,
                    record_id=f"{operation_id}:{phase}")
                observed.append((event.get("recorded_at", ""), phase, status))
            except KeyError:
                continue
        observed.sort(key=lambda item: item[0])
        latest_phase = observed[-1][1] if observed else None
        status = observed[-1][2] if observed else operation.get("status", "publishing")
        return {
            **operation,
            "status": status,
            "latest_phase": latest_phase,
            "event_count": len(observed),
            "updated_at": observed[-1][0] if observed else operation.get("created_at"),
        }

    def _provider_call(self, lease: dict, method_name: str, *args, **kwargs):
        """Renew the fenced lease immediately before each GitHub API operation."""
        renewed = self.state_store.renew_lease(
            tenant_id=lease["tenant_id"],
            namespace=self.LEASE_NAMESPACE,
            lease_key=lease["lease_key"],
            owner_id=lease["owner_id"],
            fencing_token=lease["fencing_token"],
            ttl_seconds=self.LEASE_TTL_SECONDS,
        )
        if not renewed:
            raise RuntimeError("release publication lease was lost; refusing further GitHub operations")
        method = getattr(self.release_provider, method_name)
        try:
            return method(*args, **kwargs)
        except Exception as exc:
            status_code = getattr(exc, "status", None)
            retryable_status = status_code in {408, 409, 425, 429} or (
                isinstance(status_code, int) and status_code >= 500)
            phase = "needs-reconciliation" if retryable_status or status_code is None else "provider-rejected"
            operation_id = lease.get("operation_id")
            if operation_id:
                try:
                    self.state_store.get(
                        tenant_id=lease["tenant_id"],
                        namespace=self.EVENT_NAMESPACE,
                        record_id=f"{operation_id}:{phase}")
                except KeyError:
                    self._event(
                        tenant_id=lease["tenant_id"],
                        operation_id=operation_id,
                        phase=phase,
                        payload={
                            "status": "needs_reconciliation" if phase == "needs-reconciliation" else "provider_rejected",
                            "provider_method": method_name,
                            "error_type": type(exc).__name__,
                            "http_status": status_code if isinstance(status_code, int) else None,
                        },
                    )
            raise

    LEASE_NAMESPACE = "software_release_publication_leases"
    LEASE_TTL_SECONDS = 900

    def publish(self, *, tenant_id: str, candidate_id: str,
                actor: dict, confirm_publish: bool, reason: str) -> dict:
        """Serialize publication attempts for one immutable tenant candidate.

        The state-store lease is shared by SQLite/PostgreSQL runtimes. A unique
        owner ID and monotonic fencing token prevent a stale process from
        releasing a lease acquired by a later owner.
        """
        tenant_id = _text(tenant_id, "tenant_id", 256)
        candidate_id = _text(candidate_id, "candidate_id", 256)
        owner_id = "publisher-" + uuid.uuid4().hex
        lease = self.state_store.acquire_lease(
            tenant_id=tenant_id,
            namespace=self.LEASE_NAMESPACE,
            lease_key=candidate_id,
            owner_id=owner_id,
            ttl_seconds=self.LEASE_TTL_SECONDS,
        )
        if lease is None:
            raise RuntimeError("release publication is already in progress for this candidate")
        try:
            return self._publish_with_lease(
                tenant_id=tenant_id, candidate_id=candidate_id,
                actor=actor, confirm_publish=confirm_publish, reason=reason, lease=lease)
        finally:
            self.state_store.release_lease(
                tenant_id=tenant_id,
                namespace=self.LEASE_NAMESPACE,
                lease_key=candidate_id,
                owner_id=owner_id,
                fencing_token=lease["fencing_token"],
            )

    def _publish_with_lease(self, *, tenant_id: str, candidate_id: str,
                            actor: dict, confirm_publish: bool,
                            reason: str, lease: dict) -> dict:
        tenant_id = _text(tenant_id, "tenant_id", 256)
        candidate_id = _text(candidate_id, "candidate_id", 256)
        reason = _text(reason, "reason", 1000)
        if confirm_publish is not True:
            raise ValueError("explicit publication confirmation is required")

        candidate = self.candidate_service.get_candidate(
            tenant_id=tenant_id, candidate_id=candidate_id)
        if candidate.get("tenant_id") != tenant_id:
            raise PermissionError("release candidate tenant does not match")
        approval = self.governance_service.get_approval(
            tenant_id=tenant_id, candidate_id=candidate_id)
        # Re-validate the exact H2 verification referenced by the approval.
        # Publisher is a separate trust boundary; do not trust only the
        # approval record's claimed candidate fingerprint.
        verification_id = approval.get("verification_id")
        if not isinstance(verification_id, str) or not verification_id.strip():
            raise PermissionError("release approval must reference a verification record")
        verification = self.governance_service.get_verification(
            tenant_id=tenant_id, verification_id=verification_id)
        if (not isinstance(verification, dict)
                or verification.get("tenant_id") != tenant_id
                or verification.get("verification_id") != verification_id
                or verification.get("candidate_id") != candidate_id
                or verification.get("candidate_content_sha256") != candidate.get("content_sha256")
                or verification.get("status") != "passed"):
            raise PermissionError("a matching passed release verification is required")

        if (approval.get("candidate_id") != candidate_id
                or approval.get("tenant_id") != tenant_id
                or approval.get("candidate_content_sha256") != candidate.get("content_sha256")
                or not approval.get("approval_sha256")
                or not approval.get("approver_id")):
            raise PermissionError("a matching independent release approval is required")

        actor_id = (actor.get("user_id") or actor.get("sub")) if isinstance(actor, dict) else None
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise PermissionError("trusted publisher identity is required")
        if actor_id.strip() == approval["approver_id"]:
            raise PermissionError("publisher must be different from the release approver")
        roles = actor.get("roles") or []
        if not isinstance(roles, (list, tuple, set)):
            raise PermissionError("publisher roles are invalid")
        if actor.get("is_platform_admin") is not True and "release_publisher" not in roles:
            raise PermissionError("release_publisher role is required")
        tenant_ids = actor.get("tenant_ids")
        if not isinstance(tenant_ids, (list, tuple, set)):
            tenant_ids = [actor.get("tenant_id")]
        if actor.get("is_platform_admin") is not True and tenant_id not in tenant_ids:
            raise PermissionError("publisher is not authorized for this tenant")

        source = candidate.get("source") or {}
        repository = _text(source.get("repository"), "candidate repository", 300)
        merge_sha = source.get("merge_commit_sha")
        if (not isinstance(merge_sha, str) or len(merge_sha) != 40
                or any(ch not in "0123456789abcdef" for ch in merge_sha)):
            raise RuntimeError("candidate merge commit SHA is invalid")
        tag_name = _text(candidate.get("tag_name"), "tag_name", 160)
        version = _text(candidate.get("version"), "version", 120)
        channel = candidate.get("channel")
        if channel not in {"dev", "alpha", "beta", "rc", "stable"}:
            raise RuntimeError("candidate release channel is invalid")
        prerelease = channel != "stable"
        fingerprint = candidate.get("content_sha256")
        if not isinstance(fingerprint, str) or len(fingerprint) != 64:
            raise RuntimeError("candidate fingerprint is invalid")

        operation_key = hashlib.sha256(
            "|".join((tenant_id, candidate_id, approval["approval_sha256"])).encode()
        ).hexdigest()
        operation_id = "rp-" + operation_key[:32]
        operation = {
            "schema_version": 1,
            "operation_id": operation_id,
            "tenant_id": tenant_id,
            "candidate_id": candidate_id,
            "candidate_content_sha256": fingerprint,
            "approval_sha256": approval["approval_sha256"],
            "repository": repository,
            "tag_name": tag_name,
            "target_commit_sha": merge_sha,
            "channel": channel,
            "prerelease": prerelease,
            "requested_by": actor_id.strip(),
            "reason": reason,
            "status": "publishing",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.OPERATION_NAMESPACE,
            record_id=operation_id, payload=operation,
            idempotency_key="candidate-approval-" + operation_key)
        if not claimed:
            if (existing.get("candidate_content_sha256") != fingerprint
                    or existing.get("approval_sha256") != approval["approval_sha256"]
                    or existing.get("target_commit_sha") != merge_sha):
                raise RuntimeError("publication operation identity conflicts with immutable prior claim")
            operation = existing

        lease["operation_id"] = operation_id

        # A previously completed operation is returned only after its immutable
        # completion event is found. Otherwise every retry reconciles GitHub.
        try:
            completed = self.state_store.get(
                tenant_id=tenant_id, namespace=self.EVENT_NAMESPACE,
                record_id=f"{operation_id}:published")
            if completed.get("payload", {}).get("status") == "published":
                return completed["payload"]
        except KeyError:
            pass

        tag = self._provider_call(lease, "get_tag_ref", repository, tag_name)
        if tag is None:
            try:
                self._provider_call(lease, "create_tag_ref", repository, tag_name, merge_sha)
            except Exception:
                # Creation may have succeeded remotely while the response was lost.
                tag = self._provider_call(lease, "get_tag_ref", repository, tag_name)
                if tag is None or tag.get("object_type") != "commit" or tag.get("object_sha") != merge_sha:
                    raise
            tag = self._provider_call(lease, "get_tag_ref", repository, tag_name)
        if (not isinstance(tag, dict) or tag.get("ref") != f"refs/tags/{tag_name}"
                or tag.get("object_type") != "commit"
                or tag.get("object_sha") != merge_sha):
            self._event(tenant_id=tenant_id, operation_id=operation_id,
                        phase="tag-conflict", payload={
                            "status": "blocked", "reason": "existing tag does not point to the approved merge commit",
                            "observed_tag": tag})
            raise PermissionError("existing Git tag conflicts with the approved merge commit; tag will not be moved")
        self._event(tenant_id=tenant_id, operation_id=operation_id,
                    phase="tag-verified", payload={
                        "tag_name": tag_name, "target_commit_sha": merge_sha,
                        "ref": tag.get("ref"), "object_type": tag.get("object_type"),
                        "object_sha": tag.get("object_sha")})

        release = self._provider_call(lease, "get_release_by_tag", repository, tag_name)
        if release is None:
            try:
                self._provider_call(lease, "create_release",
                    repository, tag_name, target_commit_sha=merge_sha,
                    name=f"{candidate.get('project_id', repository)} {version}",
                    body=candidate.get("release_notes") or "",
                    prerelease=prerelease)
            except Exception:
                # On timeout/conflict, never blindly create again: reconcile first.
                release = self._provider_call(lease, "get_release_by_tag", repository, tag_name)
                if release is None:
                    raise
            release = self._provider_call(lease, "get_release_by_tag", repository, tag_name)
        # Re-read the Git ref after Release creation. The ref is the
        # authoritative proof of the release's source commit; target_commitish
        # in a Release payload is not sufficient evidence.
        final_tag = self._provider_call(lease, "get_tag_ref", repository, tag_name)
        if (not isinstance(final_tag, dict)
                or final_tag.get("ref") != f"refs/tags/{tag_name}"
                or final_tag.get("object_type") != "commit"
                or final_tag.get("object_sha") != merge_sha):
            self._event(tenant_id=tenant_id, operation_id=operation_id,
                        phase="tag-conflict", payload={
                            "status": "blocked",
                            "reason": "tag changed or became unverifiable during publication",
                            "observed_tag": final_tag})
            raise PermissionError("Git tag no longer points to the approved merge commit")

        release_url = release.get("html_url") if isinstance(release, dict) else None
        parsed_release_url = urlsplit(release_url) if isinstance(release_url, str) else None
        expected_release_path = f"/{repository}/releases/"
        if (not isinstance(release, dict) or release.get("tag_name") != tag_name
                or release.get("draft") is not False
                or release.get("prerelease") is not prerelease
                or type(release.get("id")) is not int or release.get("id") < 1
                or parsed_release_url is None
                or parsed_release_url.scheme != "https"
                or parsed_release_url.hostname != "github.com"
                or parsed_release_url.username is not None
                or parsed_release_url.password is not None
                or not parsed_release_url.path.startswith(expected_release_path)
                or parsed_release_url.query or parsed_release_url.fragment):
            self._event(tenant_id=tenant_id, operation_id=operation_id,
                        phase="release-conflict", payload={
                            "status": "blocked", "reason": "existing GitHub Release metadata conflicts",
                            "observed_release": release})
            raise PermissionError("existing GitHub Release metadata conflicts with the approved candidate")
        self._event(tenant_id=tenant_id, operation_id=operation_id,
                    phase="release-verified", payload={
                        "release_id": release["id"], "tag_name": tag_name,
                        "html_url": release["html_url"], "draft": release["draft"],
                        "prerelease": release["prerelease"]})

        result = {
            "schema_version": 1,
            "status": "published",
            "operation_id": operation_id,
            "tenant_id": tenant_id,
            "candidate_id": candidate_id,
            "repository": repository,
            "version": version,
            "channel": channel,
            "tag_name": tag_name,
            "target_commit_sha": merge_sha,
            "release_id": release["id"],
            "release_url": release["html_url"],
            "prerelease": prerelease,
            "approval_sha256": approval["approval_sha256"],
            "published_by": actor_id.strip(),
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
        self._event(tenant_id=tenant_id, operation_id=operation_id,
                    phase="published", payload=result)
        return result
