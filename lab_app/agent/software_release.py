"""LAB-005I-03B-03B2H1: immutable release candidate and provenance manifest."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlparse


SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
CHANNELS = {"dev", "alpha", "beta", "rc", "stable"}
ARTIFACT_SCHEMES = {"https", "s3", "gs", "az", "artifact"}


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _required_text(value, name: str, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"{name} must be non-empty text up to {limit} characters")
    return value.strip()


def _artifact_uri(value, name: str) -> str:
    value = _required_text(value, name, 2048)
    parsed = urlparse(value)
    if parsed.scheme not in ARTIFACT_SCHEMES or not parsed.netloc:
        raise ValueError(f"{name} must be an immutable external artifact URI")
    return value


class PostgresSoftwareReleaseService:
    """Create immutable candidates using PostgresStateStore's atomic claim_once.

    Artifact bytes remain in object storage / CI artifact storage. Only immutable
    URIs, digests and provenance metadata are persisted in the tenant state store.
    """

    NAMESPACE = "software_release_candidates"

    def __init__(self, *, delivery, state_store, build_provider):
        if not callable(getattr(delivery, "get_integration", None)):
            raise ValueError("SoftwareRun delivery service is required")
        if not callable(getattr(state_store, "claim_once", None)):
            raise ValueError("durable atomic state_store.claim_once is required")
        if not callable(getattr(state_store, "get", None)):
            raise ValueError("durable state_store.get is required")
        if not callable(getattr(build_provider, "fetch_workflow_run", None)):
            raise ValueError("GitHub read provider with fetch_workflow_run is required")
        self.delivery = delivery
        self.state_store = state_store
        self.build_provider = build_provider

    @staticmethod
    def _validate_artifacts(artifacts: list[dict]) -> list[dict]:
        if not isinstance(artifacts, list) or not artifacts or len(artifacts) > 100:
            raise ValueError("one to 100 release artifacts are required")
        output = []
        names = set()
        for index, item in enumerate(artifacts):
            if not isinstance(item, dict):
                raise ValueError(f"artifact {index} must be an object")
            name = _required_text(item.get("name"), f"artifacts[{index}].name", 200)
            if name in names:
                raise ValueError("artifact names must be unique")
            names.add(name)
            digest = item.get("sha256")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise ValueError(f"artifact {name} requires a lowercase SHA-256 digest")
            size = item.get("size_bytes")
            if type(size) is not int or size < 1 or size > 2**63 - 1:
                raise ValueError(f"artifact {name} requires a positive size_bytes")
            media_type = _required_text(item.get("media_type"), f"artifact {name} media_type", 200)
            output.append({
                "name": name,
                "uri": _artifact_uri(item.get("uri"), f"artifact {name} uri"),
                "sha256": digest,
                "size_bytes": size,
                "media_type": media_type,
            })
        return sorted(output, key=lambda x: x["name"])

    @staticmethod
    def _validate_sbom(sbom: dict) -> dict:
        if not isinstance(sbom, dict):
            raise ValueError("SBOM manifest is required")
        digest = sbom.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise ValueError("SBOM requires a lowercase SHA-256 digest")
        fmt = _required_text(sbom.get("format"), "SBOM format", 40).lower()
        if fmt not in {"spdx-json", "cyclonedx-json"}:
            raise ValueError("SBOM format must be spdx-json or cyclonedx-json")
        return {
            "uri": _artifact_uri(sbom.get("uri"), "SBOM uri"),
            "sha256": digest,
            "format": fmt,
        }

    @staticmethod
    def _validate_build(build: dict, *, repository: str, merge_sha: str) -> dict:
        if not isinstance(build, dict):
            raise ValueError("build provenance is required")
        workflow_run_id = build.get("workflow_run_id")
        if type(workflow_run_id) is not int or workflow_run_id < 1:
            raise ValueError("workflow_run_id must be a positive integer")
        if build.get("conclusion") != "success":
            raise PermissionError("build workflow must have a successful conclusion")
        source_sha = build.get("source_sha")
        if not isinstance(source_sha, str) or source_sha != merge_sha:
            raise PermissionError("build source_sha must equal the verified merge commit SHA")
        workflow_url = _required_text(build.get("workflow_url"), "workflow_url", 2048)
        parsed = urlparse(workflow_url)
        expected_path = f"/{repository}/actions/runs/{workflow_run_id}"
        if parsed.scheme != "https" or parsed.netloc.lower() != "github.com" or parsed.path.rstrip("/") != expected_path:
            raise ValueError("workflow_url must identify the exact GitHub Actions run for this repository")
        workflow_name = _required_text(build.get("workflow_name"), "workflow_name", 200)
        recipe_version = _required_text(build.get("recipe_version"), "recipe_version", 120)
        return {
            "workflow_run_id": workflow_run_id,
            "workflow_url": workflow_url,
            "workflow_name": workflow_name,
            "conclusion": "success",
            "source_sha": source_sha,
            "recipe_version": recipe_version,
        }

    def create_candidate(self, *, tenant_id: str, run_id: str, version: str,
                         channel: str, tag_name: str, build_provenance: dict,
                         artifacts: list[dict], sbom: dict,
                         release_notes: str) -> dict:
        tenant_id = _required_text(tenant_id, "tenant_id", 256)
        run_id = _required_text(run_id, "run_id", 256)
        version = _required_text(version, "version", 120)
        if not SEMVER_RE.fullmatch(version):
            raise ValueError("version must follow Semantic Versioning 2.0.0")
        if channel not in CHANNELS:
            raise ValueError("channel must be one of dev, alpha, beta, rc or stable")
        tag_name = _required_text(tag_name, "tag_name", 160)
        if tag_name != "v" + version:
            raise ValueError("tag_name must be v-prefixed and match version exactly")
        release_notes = _required_text(release_notes, "release_notes", 20000)

        integration = self.delivery.get_integration(tenant_id=tenant_id, run_id=run_id)
        if integration.get("status") != "merged":
            raise PermissionError("only a merged SoftwareRun can produce a release candidate")
        publication = integration.get("publication")
        if not isinstance(publication, dict) or publication.get("provider") != "github" or publication.get("status") != "merged":
            raise PermissionError("a persisted merged GitHub publication is required")
        receipt = publication.get("result_json") or {}
        if isinstance(receipt, str):
            try:
                receipt = json.loads(receipt)
            except json.JSONDecodeError as exc:
                raise RuntimeError("persisted merge receipt is invalid") from exc
        if not isinstance(receipt, dict) or receipt.get("merged") is not True:
            raise PermissionError("GitHub merge receipt is not verified")
        repository = _required_text(receipt.get("repository"), "merged repository", 300)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise RuntimeError("persisted repository identity is invalid")
        head_sha = publication.get("commit_sha")
        merge_sha = receipt.get("merge_commit_sha")
        if not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha):
            raise RuntimeError("persisted PR head SHA is invalid")
        if not isinstance(merge_sha, str) or not SHA_RE.fullmatch(merge_sha):
            raise RuntimeError("persisted merge commit SHA is invalid")
        pr_number = publication.get("pull_request_number")
        if type(pr_number) is not int or pr_number < 1:
            raise RuntimeError("persisted pull request number is invalid")
        if receipt.get("merged_head_sha") != head_sha:
            raise PermissionError("merge receipt does not match the persisted reviewed PR head")
        if not receipt.get("merge_operation_id") or not receipt.get("merged_by"):
            raise PermissionError("merge approval provenance is incomplete")

        project_id = _required_text(integration.get("project_id"), "project_id", 256)
        requester_id = _required_text(integration.get("requester_id"), "requester_id", 256)
        code_review = integration.get("review")
        if (not isinstance(code_review, dict)
                or code_review.get("decision") != "approved"):
            raise PermissionError("an independently approved code review is required")
        code_reviewer_id = _required_text(
            code_review.get("reviewer_id"), "code_reviewer_id", 256)
        merge_approver_id = _required_text(
            receipt.get("merged_by"), "merge_approver_id", 256)
        if len({requester_id, code_reviewer_id, merge_approver_id}) != 3:
            raise PermissionError("requester, code reviewer and merge approver must be distinct")
        build = self._validate_build(
            build_provenance, repository=repository, merge_sha=merge_sha)
        remote_build = self.build_provider.fetch_workflow_run(
            repository, build["workflow_run_id"])
        if not isinstance(remote_build, dict):
            raise RuntimeError("GitHub workflow run evidence is invalid")
        remote_repository = remote_build.get("repository") or {}
        remote_repository_name = (
            remote_repository.get("full_name")
            if isinstance(remote_repository, dict) else None)
        if (remote_build.get("status") != "completed"
                or remote_build.get("conclusion") != "success"
                or remote_build.get("head_sha") != merge_sha
                or not isinstance(remote_repository_name, str)
                or remote_repository_name.lower() != repository.lower()):
            raise PermissionError(
                "GitHub Actions run must be completed successfully for the exact merge commit and repository")
        remote_url = remote_build.get("html_url")
        if remote_url and remote_url.rstrip("/") != build["workflow_url"].rstrip("/"):
            raise PermissionError("declared workflow URL does not match GitHub's workflow run")
        if remote_build.get("name") and remote_build["name"] != build["workflow_name"]:
            raise PermissionError("declared workflow name does not match GitHub")
        build["verified_at"] = datetime.now(timezone.utc).isoformat()
        build["verified_repository"] = repository
        build["remote_status"] = remote_build.get("status")
        artifact_manifest = self._validate_artifacts(artifacts)
        sbom_manifest = self._validate_sbom(sbom)
        candidate_body = {
            "schema_version": 1,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "run_id": run_id,
            "version": version,
            "channel": channel,
            "tag_name": tag_name,
            "state": "candidate",
            "separation_of_duties": {
                "requester_id": requester_id,
                "code_reviewer_id": code_reviewer_id,
                "merge_approver_id": merge_approver_id,
            },
            "source": {
                "provider": "github",
                "repository": repository,
                "pull_request_number": pr_number,
                "pull_request_url": publication.get("pull_request_url"),
                "reviewed_head_sha": head_sha,
                "merge_commit_sha": merge_sha,
                "merge_operation_id": receipt["merge_operation_id"],
                "merged_by": receipt["merged_by"],
                "merge_method": receipt.get("merge_method"),
            },
            "build_provenance": build,
            "artifacts": artifact_manifest,
            "sbom": sbom_manifest,
            "release_notes": release_notes,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        fingerprint_body = dict(candidate_body)
        fingerprint_body.pop("created_at")
        fingerprint_build = dict(fingerprint_body["build_provenance"])
        # Verification timestamps vary across safe retries; evidence identity does not.
        fingerprint_build.pop("verified_at", None)
        fingerprint_body["build_provenance"] = fingerprint_build
        fingerprint = _sha256(_canonical(fingerprint_body))
        candidate_key = _sha256("|".join((tenant_id, project_id, version)))
        candidate_id = "rc-" + candidate_key[:32]
        candidate = {
            **candidate_body,
            "candidate_id": candidate_id,
            "content_sha256": fingerprint,
        }
        claimed, existing = self.state_store.claim_once(
            tenant_id=tenant_id, namespace=self.NAMESPACE,
            record_id=candidate_id, payload=candidate,
            idempotency_key="version-" + candidate_key)
        if not claimed:
            if existing.get("content_sha256") != fingerprint:
                raise ValueError("release version already has a different immutable candidate")
            return existing
        return candidate

    def get_candidate(self, *, tenant_id: str, candidate_id: str) -> dict:
        tenant_id = _required_text(tenant_id, "tenant_id", 256)
        candidate_id = _required_text(candidate_id, "candidate_id", 256)
        return self.state_store.get(
            tenant_id=tenant_id, namespace=self.NAMESPACE,
            record_id=candidate_id)
