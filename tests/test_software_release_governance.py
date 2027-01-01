import tempfile
import unittest
from pathlib import Path

from lab_app.agent.software_release_governance import SoftwareReleaseGovernanceService
from lab_app.agent.state_store import SQLiteStateStore


class FakeCandidateService:
    def __init__(self):
        self.candidate = {
            "candidate_id": "rc-123",
            "tenant_id": "tenant-a",
            "content_sha256": "a" * 64,
            "artifacts": [{
                "name": "app.tar.gz", "uri": "s3://bucket/app.tar.gz",
                "sha256": "b" * 64, "size_bytes": 100,
            }],
            "sbom": {
                "uri": "s3://bucket/sbom.json", "sha256": "c" * 64,
                "format": "spdx-json",
            },
            "separation_of_duties": {
                "requester_id": "requester",
                "code_reviewer_id": "reviewer",
                "merge_approver_id": "merger",
            },
        }

    def get_candidate(self, *, tenant_id, candidate_id):
        if tenant_id != "tenant-a" or candidate_id != "rc-123":
            raise KeyError("candidate not found")
        return self.candidate


class FakeArtifactVerifier:
    def __init__(self):
        self.mismatch = False
        self.calls = []

    def verify(self, **kwargs):
        self.calls.append(kwargs)
        digest = kwargs["expected_sha256"]
        if self.mismatch:
            digest = "f" * 64
        return {
            "sha256": digest,
            "size_bytes": kwargs.get("expected_size_bytes") or 80,
        }


class FakeSBOMValidator:
    def __init__(self):
        self.valid = True

    def validate(self, **kwargs):
        return {"valid": self.valid, "package_count": 17, "errors": []}


class FakePolicyEvaluator:
    def __init__(self):
        self.passed = True

    def evaluate(self, **kwargs):
        return {
            "passed": self.passed,
            "policy_version": "policy-2027.1",
            "findings": [],
        }


class SoftwareReleaseGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "governance.db")
        self.candidates = FakeCandidateService()
        self.artifacts = FakeArtifactVerifier()
        self.sbom = FakeSBOMValidator()
        self.policy = FakePolicyEvaluator()
        self.service = SoftwareReleaseGovernanceService(
            candidate_service=self.candidates, state_store=self.store,
            artifact_verifier=self.artifacts, sbom_validator=self.sbom,
            policy_evaluator=self.policy)

    def tearDown(self):
        self.temp.cleanup()

    def approver(self, user="release-approver"):
        return {"user_id": user, "tenant_id": "tenant-a",
                "tenant_ids": ["tenant-a"], "roles": ["release_approver"]}

    def verify(self):
        return self.service.verify_candidate(
            tenant_id="tenant-a", candidate_id="rc-123")

    def test_artifacts_sbom_and_policy_pass(self):
        result = self.verify()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(len(result["artifact_checks"]), 1)
        self.assertTrue(result["sbom_validation"]["valid"])
        self.assertTrue(result["policy_evaluation"]["passed"])
        self.assertEqual(len(self.artifacts.calls), 2)

    def test_artifact_digest_mismatch_fails_closed(self):
        self.artifacts.mismatch = True
        result = self.verify()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "PermissionError")

    def test_invalid_sbom_fails_closed(self):
        self.sbom.valid = False
        result = self.verify()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "PermissionError")

    def test_policy_failure_fails_closed(self):
        self.policy.passed = False
        result = self.verify()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "PermissionError")

    def test_release_approval_requires_passed_verification(self):
        self.artifacts.mismatch = True
        failed = self.verify()
        with self.assertRaises(PermissionError):
            self.service.approve_candidate(
                tenant_id="tenant-a", candidate_id="rc-123",
                verification_id=failed["verification_id"],
                reviewer=self.approver(), confirm_approval=True,
                reason="Reviewed candidate.")

    def test_approver_must_be_independent_of_all_prior_actors(self):
        passed = self.verify()
        for actor in ("requester", "reviewer", "merger"):
            with self.assertRaises(PermissionError):
                self.service.approve_candidate(
                    tenant_id="tenant-a", candidate_id="rc-123",
                    verification_id=passed["verification_id"],
                    reviewer=self.approver(actor), confirm_approval=True,
                    reason="Reviewed candidate.")

    def test_release_approver_role_is_required(self):
        passed = self.verify()
        with self.assertRaises(PermissionError):
            self.service.approve_candidate(
                tenant_id="tenant-a", candidate_id="rc-123",
                verification_id=passed["verification_id"],
                reviewer={"user_id": "admin", "tenant_id": "tenant-a",
                          "roles": ["admin"]},
                confirm_approval=True, reason="Reviewed candidate.")

    def test_successful_release_approval_is_immutable_and_idempotent(self):
        passed = self.verify()
        kwargs = {
            "tenant_id": "tenant-a", "candidate_id": "rc-123",
            "verification_id": passed["verification_id"],
            "reviewer": self.approver(), "confirm_approval": True,
            "reason": "Release evidence and risk review completed.",
        }
        first = self.service.approve_candidate(**kwargs)
        second = self.service.approve_candidate(**kwargs)
        self.assertEqual(first["approval_sha256"], second["approval_sha256"])
        with self.assertRaises(ValueError):
            self.service.approve_candidate(**dict(
                kwargs, reason="Changed reason cannot overwrite approval."))

    def test_verification_is_bound_to_candidate_revision(self):
        passed = self.verify()
        self.candidates.candidate["content_sha256"] = "e" * 64
        with self.assertRaises(PermissionError):
            self.service.approve_candidate(
                tenant_id="tenant-a", candidate_id="rc-123",
                verification_id=passed["verification_id"],
                reviewer=self.approver(), confirm_approval=True,
                reason="Reviewed candidate.")

    def test_missing_adapter_is_rejected(self):
        with self.assertRaises(ValueError):
            SoftwareReleaseGovernanceService(
                candidate_service=self.candidates, state_store=self.store,
                artifact_verifier=None, sbom_validator=self.sbom,
                policy_evaluator=self.policy)


if __name__ == "__main__":
    unittest.main()
