"""Tenant-scoped administrative API for SoftwareRun delivery gates."""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from typing import Literal


class _ScopedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=256)


class IntegrationRequest(_ScopedRequest):
    repository_id: str = Field(min_length=1, max_length=256)


class QualityGateRequest(_ScopedRequest):
    profile_id: str = Field(min_length=1, max_length=120)


class CodeReviewRequest(_ScopedRequest):
    approved: StrictBool
    comment: str = Field(default="", max_length=4000)


class ReleaseRequest(_ScopedRequest):
    confirm_review_completed: StrictBool


class ReviewFeedbackDecisionRequest(_ScopedRequest):
    approved: StrictBool
    comment: str = Field(default="", max_length=4000)


class MergeRequest(_ScopedRequest):
    confirm_merge: StrictBool
    reason: str = Field(min_length=1, max_length=1000)
    merge_method: Literal["squash", "merge", "rebase"] = "squash"


class ReleaseArtifactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    uri: str = Field(min_length=1, max_length=2048)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: StrictInt = Field(gt=0)
    media_type: str = Field(min_length=1, max_length=200)


class ReleaseSBOMRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uri: str = Field(min_length=1, max_length=2048)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    format: Literal["spdx-json", "cyclonedx-json"]


class ReleaseBuildProvenanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_run_id: StrictInt = Field(gt=0)
    workflow_url: str = Field(min_length=1, max_length=2048)
    workflow_name: str = Field(min_length=1, max_length=200)
    conclusion: Literal["success"]
    source_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    recipe_version: str = Field(min_length=1, max_length=120)


class ReleaseCandidateRequest(_ScopedRequest):
    version: str = Field(min_length=1, max_length=120)
    channel: Literal["dev", "alpha", "beta", "rc", "stable"]
    tag_name: str = Field(min_length=1, max_length=160)
    build_provenance: ReleaseBuildProvenanceRequest
    artifacts: list[ReleaseArtifactRequest] = Field(min_length=1, max_length=100)
    sbom: ReleaseSBOMRequest
    release_notes: str = Field(min_length=1, max_length=20000)


class ReleaseVerificationRequest(_ScopedRequest):
    pass


class ReleaseApprovalRequest(_ScopedRequest):
    verification_id: str = Field(min_length=1, max_length=256)
    confirm_approval: StrictBool
    reason: str = Field(min_length=1, max_length=1000)


class ReleasePublishRequest(_ScopedRequest):
    confirm_publish: StrictBool
    reason: str = Field(min_length=1, max_length=1000)


class ReleaseReconciliationRequest(_ScopedRequest):
    pass


def install_software_run_delivery_api(app: FastAPI, *, delivery,
                                      admin_authorizer, pr_lifecycle=None,
                                      remediation_service=None, merge_service=None,
                                      release_service=None,
                                      release_governance_service=None,
                                      release_publisher=None,
                                      release_reconciliation_service=None,
                                      prefix: str = "/api") -> None:
    """Mount tenant-scoped operator actions; Agent Nodes cannot approve or publish releases."""
    router = APIRouter(prefix=prefix)

    def authorize(principal, tenant_id):
        if not isinstance(principal, dict):
            raise HTTPException(status_code=403, detail="trusted admin principal required")
        actor = principal.get("sub") or principal.get("user_id")
        allowed = principal.get("tenant_ids")
        if not isinstance(allowed, (list, tuple, set)):
            allowed = [principal.get("tenant_id")]
        if (not isinstance(actor, str) or not actor.strip()
                or (principal.get("is_platform_admin") is not True
                    and tenant_id not in allowed)):
            raise HTTPException(status_code=403, detail="tenant administration access denied")
        return principal

    def invoke(fn):
        try:
            return fn()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/admin/software-runs/{run_id}/delivery")
    def get_delivery(run_id: str, tenant_id: str,
                     principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        return invoke(lambda: delivery.get_integration(tenant_id=tenant_id, run_id=run_id))

    @router.post("/admin/software-runs/{run_id}/delivery/integrate")
    def integrate(run_id: str, request: IntegrationRequest,
                  principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        return invoke(lambda: delivery.prepare_integration(
            tenant_id=request.tenant_id, run_id=run_id,
            repository_id=request.repository_id))

    @router.post("/admin/software-runs/{run_id}/delivery/test")
    def test(run_id: str, request: QualityGateRequest,
             principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        return invoke(lambda: delivery.run_quality_gate(
            tenant_id=request.tenant_id, run_id=run_id,
            profile_id=request.profile_id))

    @router.post("/admin/software-runs/{run_id}/delivery/review")
    def review(run_id: str, request: CodeReviewRequest,
               principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        return invoke(lambda: delivery.decide_code_review(
            tenant_id=request.tenant_id, run_id=run_id,
            reviewer=principal, approved=request.approved,
            comment=request.comment))

    @router.post("/admin/software-runs/{run_id}/delivery/publish")
    def publish(run_id: str, request: _ScopedRequest,
                principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        return invoke(lambda: delivery.publish_approved_run(
            tenant_id=request.tenant_id, run_id=run_id))

    @router.post("/admin/software-runs/{run_id}/delivery/pr-sync")
    def sync_pr(run_id: str, request: _ScopedRequest,
                principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if pr_lifecycle is None:
            raise HTTPException(status_code=503, detail="PR lifecycle synchronization is not configured")
        return invoke(lambda: pr_lifecycle.sync_run(
            tenant_id=request.tenant_id, run_id=run_id))

    @router.get("/admin/software-runs/{run_id}/delivery/pr-status")
    def get_pr_status(run_id: str, tenant_id: str,
                      principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if pr_lifecycle is None:
            raise HTTPException(status_code=503, detail="PR lifecycle synchronization is not configured")
        return invoke(lambda: pr_lifecycle.get(tenant_id=tenant_id, run_id=run_id))

    @router.post("/admin/software-runs/{run_id}/delivery/review-feedback/sync")
    def sync_review_feedback(run_id: str, request: _ScopedRequest,
                             principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if remediation_service is None:
            raise HTTPException(status_code=503, detail="PR remediation service is not configured")
        return invoke(lambda: remediation_service.collect(
            tenant_id=request.tenant_id, run_id=run_id))

    @router.get("/admin/software-runs/{run_id}/delivery/review-feedback/{feedback_id}")
    def get_review_feedback(run_id: str, feedback_id: str, tenant_id: str,
                            principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if remediation_service is None:
            raise HTTPException(status_code=503, detail="PR remediation service is not configured")
        def load_feedback():
            record = remediation_service.get(tenant_id=tenant_id, feedback_id=feedback_id)
            if record.get("source_run_id") != run_id:
                raise PermissionError("feedback does not belong to this SoftwareRun")
            return record
        return invoke(load_feedback)

    @router.post("/admin/software-runs/{run_id}/delivery/review-feedback/{feedback_id}/decision")
    def decide_review_feedback(run_id: str, feedback_id: str,
                               request: ReviewFeedbackDecisionRequest,
                               principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if remediation_service is None:
            raise HTTPException(status_code=503, detail="PR remediation service is not configured")
        def decide():
            record = remediation_service.get(
                tenant_id=request.tenant_id, feedback_id=feedback_id)
            if record.get("source_run_id") != run_id:
                raise PermissionError("feedback does not belong to this SoftwareRun")
            return remediation_service.decide(
                tenant_id=request.tenant_id, feedback_id=feedback_id,
                reviewer=principal, approved=request.approved,
                comment=request.comment)
        return invoke(decide)

    @router.post("/admin/software-runs/{run_id}/delivery/merge")
    def merge(run_id: str, request: MergeRequest,
              principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if merge_service is None:
            raise HTTPException(status_code=503, detail="PR merge service is not configured")
        return invoke(lambda: merge_service.approve_and_merge(
            tenant_id=request.tenant_id, run_id=run_id, reviewer=principal,
            confirm_merge=request.confirm_merge, reason=request.reason,
            merge_method=request.merge_method))

    @router.post("/admin/software-runs/{run_id}/delivery/merge/{merge_id}/reconcile")
    def reconcile_merge(run_id: str, merge_id: str, tenant_id: str,
                        principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if merge_service is None:
            raise HTTPException(status_code=503, detail="PR merge service is not configured")
        return invoke(lambda: merge_service.reconcile(
            tenant_id=tenant_id, run_id=run_id, merge_id=merge_id,
            reviewer=principal))

    @router.post("/admin/software-runs/{run_id}/release-candidates")
    def create_release_candidate(run_id: str, request: ReleaseCandidateRequest,
                                 principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if release_service is None:
            raise HTTPException(status_code=503, detail="release candidate service is not configured")
        return invoke(lambda: release_service.create_candidate(
            tenant_id=request.tenant_id, run_id=run_id,
            version=request.version, channel=request.channel,
            tag_name=request.tag_name,
            build_provenance=request.build_provenance.model_dump(),
            artifacts=[item.model_dump() for item in request.artifacts],
            sbom=request.sbom.model_dump(), release_notes=request.release_notes))

    @router.get("/admin/release-candidates/{candidate_id}")
    def get_release_candidate(candidate_id: str, tenant_id: str,
                              principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if release_service is None:
            raise HTTPException(status_code=503, detail="release candidate service is not configured")
        return invoke(lambda: release_service.get_candidate(
            tenant_id=tenant_id, candidate_id=candidate_id))

    @router.post("/admin/release-candidates/{candidate_id}/verify")
    def verify_release_candidate(candidate_id: str, request: ReleaseVerificationRequest,
                                 principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if release_governance_service is None:
            raise HTTPException(status_code=503, detail="release verification adapters are not configured")
        return invoke(lambda: release_governance_service.verify_candidate(
            tenant_id=request.tenant_id, candidate_id=candidate_id))

    @router.get("/admin/release-verifications/{verification_id}")
    def get_release_verification(verification_id: str, tenant_id: str,
                                 principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if release_governance_service is None:
            raise HTTPException(status_code=503, detail="release verification adapters are not configured")
        return invoke(lambda: release_governance_service.get_verification(
            tenant_id=tenant_id, verification_id=verification_id))

    @router.post("/admin/release-candidates/{candidate_id}/approve")
    def approve_release_candidate(candidate_id: str, request: ReleaseApprovalRequest,
                                  principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if release_governance_service is None:
            raise HTTPException(status_code=503, detail="release governance is not configured")
        return invoke(lambda: release_governance_service.approve_candidate(
            tenant_id=request.tenant_id, candidate_id=candidate_id,
            verification_id=request.verification_id, reviewer=principal,
            confirm_approval=request.confirm_approval, reason=request.reason))

    @router.get("/admin/release-candidates/{candidate_id}/approval")
    def get_release_approval(candidate_id: str, tenant_id: str,
                             principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if release_governance_service is None:
            raise HTTPException(status_code=503, detail="release governance is not configured")
        return invoke(lambda: release_governance_service.get_approval(
            tenant_id=tenant_id, candidate_id=candidate_id))

    @router.post("/admin/release-candidates/{candidate_id}/publish")
    def publish_release_candidate(candidate_id: str, request: ReleasePublishRequest,
                                  principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if release_publisher is None:
            raise HTTPException(status_code=503, detail="GitHub Release publisher is not configured")
        return invoke(lambda: release_publisher.publish(
            tenant_id=request.tenant_id, candidate_id=candidate_id,
            actor=principal, confirm_publish=request.confirm_publish,
            reason=request.reason))

    @router.get("/admin/release-publications/{operation_id}")
    def get_release_publication(operation_id: str, tenant_id: str,
                                principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if release_publisher is None:
            raise HTTPException(status_code=503, detail="GitHub Release publisher is not configured")
        return invoke(lambda: release_publisher.get_publication(
            tenant_id=tenant_id, operation_id=operation_id))

    @router.post("/admin/release-publications/{operation_id}/reconcile")
    def reconcile_release_publication(operation_id: str,
                                      request: ReleaseReconciliationRequest,
                                      principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if release_reconciliation_service is None:
            raise HTTPException(status_code=503, detail="release reconciliation is not configured")
        actor = principal.get("sub") or principal.get("user_id") or ""
        return invoke(lambda: release_reconciliation_service.reconcile(
            tenant_id=request.tenant_id, operation_id=operation_id,
            requested_by=actor))

    @router.get("/admin/release-reconciliations/{reconciliation_id}")
    def get_release_reconciliation(reconciliation_id: str, tenant_id: str,
                                   principal=Depends(admin_authorizer)):
        authorize(principal, tenant_id)
        if release_reconciliation_service is None:
            raise HTTPException(status_code=503, detail="release reconciliation is not configured")
        return invoke(lambda: release_reconciliation_service.get_reconciliation(
            tenant_id=tenant_id, reconciliation_id=reconciliation_id))

    @router.post("/admin/software-runs/{run_id}/delivery/release-workspace")
    def release(run_id: str, request: ReleaseRequest,
                principal=Depends(admin_authorizer)):
        authorize(principal, request.tenant_id)
        if request.confirm_review_completed is not True:
            raise HTTPException(status_code=422, detail="explicit review completion confirmation required")
        return invoke(lambda: delivery.release_integration_workspace(
            tenant_id=request.tenant_id, run_id=run_id))

    app.include_router(router)
