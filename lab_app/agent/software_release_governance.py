"""LAB-005I-03B-03B2H2: release verification and independent approval."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _text(value, name: str, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{name} must be non-empty text up to {limit} characters")
    return value.strip()


class SoftwareReleaseGovernanceService:
    """Verifies immutable release manifests and records separate human approval.

    Adapters are injected by the trusted host. No object-store credential or
    security scanner credential is passed to Agent Nodes.
    """

    VERIFICATION_NAMESPACE = "software_release_verifications"
    APPROVAL_NAMESPACE = "software_release_approvals"

    def __init__(self, *, candidate_service, state_store, artifact_verifier,
                 sbom_validator, policy_evaluator):
        if not callable(getattr(candidate_service, "get_candidate", None)):
            raise ValueError("release candidate service is required")
        if not callable(getattr(state_store, "claim_once", None)):
            raise ValueError("durable atomic state_store.claim_once is required")
        if not callable(getattr(artifact_verifier, "verify", None)):
            raise ValueError("artifact verifier adapter is required")
        if not callable(getattr(sbom_validator, "validate", None)):
            raise ValueError("SBOM validator adapter is required")
        if not callable(getattr(policy_evaluator, "evaluate", None)):
            raise ValueError("release policy evaluator is required")
        self.candidate_service = candidate_service
        self.state_store = state_store
        self.artifact_verifier = artifact_verifier
        self.sbom_validator = sbom_validator
        self.policy_evaluator = policy_evaluator

    @staticmethod
    def _validate_digest_result(result: dict, *, expected_sha256: str,
                                expected_size: int | None, label: str) -> dict:
        if not isinstance(result, dict):
            raise RuntimeError(f"{label} verifier returned an invalid result")
        actual_sha = result.get("sha256")
        actual_size = result.get("size_bytes")
        if not isinstance(actual_sha, str) or actual_sha != expected_sha256:
            raise PermissionError(f"{label} SHA-256 does not match the immutable manifest")
        if type(actual_size) is not int or actual_size < 1:
            raise RuntimeError(f"{label} verifier did not return a valid byte size")
        if expected_size is not None and actual_size != expected_size:
            raise PermissionError(f"{label} byte size does not match the immutable manifest")
        return {"sha256": actual_sha, "size_bytes": actual_size}

    def verify_candidate(self, *, tenant_id: str, candidate_id: str) -> dict:
        tenant_id = _text(tenant_id, "tenant_id", 256)
        candidate_id = _text(candidate_id, "candidate_id", 256)
        candidate = self.candidate_service.get_candidate(
            tenant_id=tenant_id, candidate_id=candidate_id)
        verification_id = "rv-" + uuid.uuid4().hex
        artifact_checks = []
        sbom_check = None
        sbom_validation = None
        policy_result = None
        status = "passed"
        error_code = None
        try:
            for artifact in candidate.get("artifacts", []):
                observed = self.artifact_verifier.verify(
                    tenant_id=tenant_id, candidate_id=candidate_id,
                    uri=artifact["uri"], expected_sha256=artifact["sha256"],
                    expected_size_bytes=artifact["size_bytes"])
                verified = self._validate_digest_result(
                    observed, expected_sha256=artifact["sha256"],
                    expected_size=artifact["size_bytes"], label=artifact["name"])
                artifact_checks.append({"name": artifact["name"], **verified})

            sbom = candidate["sbom"]
            observed_sbom = self.artifact_verifier.verify(
                tenant_id=tenant_id, candidate_id=candidate_id,
                uri=sbom["uri"], expected_sha256=sbom["sha256"],
                expected_size_bytes=None)
            sbom_check = self._validate_digest_result(
                observed_sbom, expected_sha256=sbom["sha256"],
                expected_size=None, label="SBOM")
            sbom_validation = self.sbom_validator.validate(
                tenant_id=tenant_id, candidate_id=candidate_id,
                uri=sbom["uri"], format=sbom["format"],
                expected_sha256=sbom["sha256"])
            if not isinstance(sbom_validation, dict):
                raise RuntimeError("SBOM validator returned an invalid result")
            sbom_validation = json.loads(_canonical(sbom_validation))
            if sbom_validation.get("valid") is not True:
                raise PermissionError("SBOM semantic validation failed")

            policy_result = self.policy_evaluator.evaluate(
                candidate=candidate,
                artifact_checks=artifact_checks,
                sbom_validation=sbom_validation)
            if not isinstance(policy_result, dict):
                raise RuntimeError("release policy evaluator returned an invalid result")
            policy_version = _text(policy_result.get("policy_version"),
                                   "policy_version", 120)
            findings = policy_result.get("findings", [])
            if not isinstance(findings, list) or len(findings) > 500:
                raise RuntimeError("release policy findings are invalid")
            findings = json.loads(_canonical({"findings": findings}))["findings"]
            policy_passed = policy_result.get("passed") is True
            policy_result = {
                "passed": policy_passed, "policy_version": policy_version,
                "findings": findings,
            }
            if not policy_passed:
                raise PermissionError("release security and license policy did not pass")
        except Exception as exc:
            status = "failed"
            error_code = type(exc).__name__

        record = {
            "schema_version": 1,
            "verification_id": verification_id,
            "candidate_id": candidate_id,
            "candidate_content_sha256": candidate["content_sha256"],
            "tenant_id": tenant_id,
            "status": status,
            "artifact_checks": artifact_checks,
            "sbom_check": sbom_check,
            "sbom_validation": sbom_validation,
            "policy_evaluation": policy_result,
            "error_code": error_code,
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }
        self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.VERIFICATION_NAMESPACE,
            record_id=verification_id, payload=record,
            idempotency_key=verification_id)
        return record

    def get_verification(self, *, tenant_id: str, verification_id: str) -> dict:
        return self.state_store.get(
            tenant_id=_text(tenant_id, "tenant_id", 256),
            namespace=self.VERIFICATION_NAMESPACE,
            record_id=_text(verification_id, "verification_id", 256))

    @staticmethod
    def _approver(reviewer: dict, candidate: dict) -> str:
        if not isinstance(reviewer, dict):
            raise PermissionError("trusted release approver context is required")
        actor = reviewer.get("user_id") or reviewer.get("sub")
        if not isinstance(actor, str) or not actor.strip():
            raise PermissionError("release approver identity is required")
        platform_admin = reviewer.get("is_platform_admin") is True
        roles = reviewer.get("roles") or []
        if not isinstance(roles, (list, tuple, set)):
            raise PermissionError("release approver roles are invalid")
        if not platform_admin and "release_approver" not in roles:
            raise PermissionError("release_approver role is required")
        tenant_ids = reviewer.get("tenant_ids")
        if not isinstance(tenant_ids, (list, tuple, set)):
            tenant_ids = [reviewer.get("tenant_id")]
        if not platform_admin and candidate["tenant_id"] not in tenant_ids:
            raise PermissionError("release approver is not authorized for this tenant")
        separated = candidate.get("separation_of_duties") or {}
        prohibited = {
            separated.get("requester_id"),
            separated.get("code_reviewer_id"),
            separated.get("merge_approver_id"),
        }
        if actor.strip() in prohibited:
            raise PermissionError("release approver must be distinct from requester, code reviewer and merge approver")
        return actor.strip()

    def approve_candidate(self, *, tenant_id: str, candidate_id: str,
                          verification_id: str, reviewer: dict,
                          confirm_approval: bool, reason: str) -> dict:
        if confirm_approval is not True:
            raise ValueError("explicit release approval confirmation is required")
        reason = _text(reason, "reason", 1000)
        candidate = self.candidate_service.get_candidate(
            tenant_id=_text(tenant_id, "tenant_id", 256),
            candidate_id=_text(candidate_id, "candidate_id", 256))
        actor_id = self._approver(reviewer, candidate)
        verification = self.get_verification(
            tenant_id=tenant_id, verification_id=verification_id)
        if (verification.get("candidate_id") != candidate_id
                or verification.get("candidate_content_sha256") != candidate.get("content_sha256")):
            raise PermissionError("verification evidence does not belong to this candidate revision")
        if verification.get("status") != "passed":
            raise PermissionError("a passed release verification is required before approval")
        body = {
            "schema_version": 1,
            "tenant_id": tenant_id,
            "candidate_id": candidate_id,
            "candidate_content_sha256": candidate["content_sha256"],
            "verification_id": verification_id,
            "approver_id": actor_id,
            "reason": reason,
            "approved_at": datetime.now(timezone.utc).isoformat(),
        }
        fingerprint_body = dict(body)
        fingerprint_body.pop("approved_at")
        fingerprint = hashlib.sha256(_canonical(fingerprint_body).encode("utf-8")).hexdigest()
        approval = {**body, "approval_sha256": fingerprint}
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.APPROVAL_NAMESPACE,
            record_id=candidate_id, payload=approval,
            idempotency_key="candidate-" + candidate_id)
        if not claimed:
            if existing.get("approval_sha256") != fingerprint:
                raise ValueError("candidate already has a different immutable release approval")
            return existing
        return approval

    def get_approval(self, *, tenant_id: str, candidate_id: str) -> dict:
        return self.state_store.get(
            tenant_id=_text(tenant_id, "tenant_id", 256),
            namespace=self.APPROVAL_NAMESPACE,
            record_id=_text(candidate_id, "candidate_id", 256))
