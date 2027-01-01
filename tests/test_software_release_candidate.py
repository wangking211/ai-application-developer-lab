import tempfile
import unittest
from pathlib import Path

from lab_app.agent.software_release import PostgresSoftwareReleaseService
from lab_app.agent.state_store import SQLiteStateStore


HEAD = "a" * 40
MERGE = "b" * 40
DIGEST = "c" * 64
SBOM_DIGEST = "d" * 64


class FakeDelivery:
    def __init__(self, status="merged"):
        self.integration = {
            "project_id": "project-a",
            "requester_id": "requester",
            "review": {"reviewer_id": "code-reviewer", "decision": "approved"},
            "status": status,
            "publication": {
                "provider": "github",
                "status": "merged" if status == "merged" else "pull_request_open",
                "commit_sha": HEAD,
                "pull_request_number": 7,
                "pull_request_url": "https://github.com/acme/app/pull/7",
                "result_json": {
                    "repository": "acme/app",
                    "merged": True,
                    "merge_commit_sha": MERGE,
                    "merged_head_sha": HEAD,
                    "merge_operation_id": "merge-op-7",
                    "merged_by": "merge-approver",
                    "merge_method": "squash",
                },
            },
        }

    def get_integration(self, *, tenant_id, run_id):
        if tenant_id != "tenant-a" or run_id != "run-a":
            raise KeyError("SoftwareRun integration not found")
        return self.integration


class FakeBuildProvider:
    def __init__(self):
        self.result = {
            "status": "completed", "conclusion": "success",
            "head_sha": MERGE,
            "repository": {"full_name": "acme/app"},
            "html_url": "https://github.com/acme/app/actions/runs/1234",
            "name": "release-build",
        }
        self.calls = []

    def fetch_workflow_run(self, repository, workflow_run_id):
        self.calls.append((repository, workflow_run_id))
        return dict(self.result)


class SoftwareReleaseCandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "release.db")
        self.delivery = FakeDelivery()
        self.build_provider = FakeBuildProvider()
        self.service = PostgresSoftwareReleaseService(
            delivery=self.delivery, state_store=self.store,
            build_provider=self.build_provider)
        self.kwargs = {
            "tenant_id": "tenant-a",
            "run_id": "run-a",
            "version": "1.2.3",
            "channel": "stable",
            "tag_name": "v1.2.3",
            "build_provenance": {
                "workflow_run_id": 1234,
                "workflow_url": "https://github.com/acme/app/actions/runs/1234",
                "workflow_name": "release-build",
                "conclusion": "success",
                "source_sha": MERGE,
                "recipe_version": "build-v2",
            },
            "artifacts": [{
                "name": "app-linux-amd64.tar.gz",
                "uri": "s3://release-artifacts/acme/app/1.2.3/app-linux-amd64.tar.gz",
                "sha256": DIGEST,
                "size_bytes": 1024,
                "media_type": "application/gzip",
            }],
            "sbom": {
                "uri": "s3://release-artifacts/acme/app/1.2.3/sbom.spdx.json",
                "sha256": SBOM_DIGEST,
                "format": "spdx-json",
            },
            "release_notes": "Initial stable release.",
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_candidate_with_pinned_merge_and_artifact_provenance(self):
        result = self.service.create_candidate(**self.kwargs)
        self.assertEqual(result["state"], "candidate")
        self.assertEqual(result["source"]["merge_commit_sha"], MERGE)
        self.assertEqual(result["build_provenance"]["source_sha"], MERGE)
        self.assertEqual(result["artifacts"][0]["sha256"], DIGEST)
        self.assertEqual(result["sbom"]["sha256"], SBOM_DIGEST)
        loaded = self.service.get_candidate(
            tenant_id="tenant-a", candidate_id=result["candidate_id"])
        self.assertEqual(loaded["content_sha256"], result["content_sha256"])

    def test_same_version_and_same_manifest_is_idempotent(self):
        first = self.service.create_candidate(**self.kwargs)
        second = self.service.create_candidate(**self.kwargs)
        self.assertEqual(first["candidate_id"], second["candidate_id"])
        self.assertEqual(first["content_sha256"], second["content_sha256"])

    def test_same_version_with_changed_manifest_is_rejected(self):
        self.service.create_candidate(**self.kwargs)
        changed = dict(self.kwargs)
        changed["release_notes"] = "Different content for same immutable version."
        with self.assertRaisesRegex(ValueError, "different immutable candidate"):
            self.service.create_candidate(**changed)

    def test_unmerged_run_cannot_create_candidate(self):
        self.delivery.integration["status"] = "pull_request_open"
        with self.assertRaises(PermissionError):
            self.service.create_candidate(**self.kwargs)

    def test_build_must_be_for_exact_merge_commit(self):
        changed = dict(self.kwargs)
        changed["build_provenance"] = dict(
            changed["build_provenance"], source_sha=HEAD)
        with self.assertRaisesRegex(PermissionError, "merge commit SHA"):
            self.service.create_candidate(**changed)

    def test_failed_build_is_rejected(self):
        changed = dict(self.kwargs)
        changed["build_provenance"] = dict(
            changed["build_provenance"], conclusion="failure")
        with self.assertRaises(PermissionError):
            self.service.create_candidate(**changed)

    def test_artifact_and_sbom_digests_are_mandatory(self):
        changed = dict(self.kwargs)
        changed["artifacts"] = [dict(changed["artifacts"][0], sha256="bad")]
        with self.assertRaises(ValueError):
            self.service.create_candidate(**changed)
        changed = dict(self.kwargs)
        changed["sbom"] = dict(changed["sbom"], sha256="bad")
        with self.assertRaises(ValueError):
            self.service.create_candidate(**changed)

    def test_remote_workflow_run_is_checked_against_merge_commit(self):
        self.build_provider.result["head_sha"] = HEAD
        with self.assertRaisesRegex(PermissionError, "exact merge commit"):
            self.service.create_candidate(**self.kwargs)

    def test_remote_workflow_run_must_be_completed_and_successful(self):
        self.build_provider.result["status"] = "in_progress"
        with self.assertRaises(PermissionError):
            self.service.create_candidate(**self.kwargs)

    def test_semver_rejects_leading_zero_numeric_components(self):
        changed = dict(self.kwargs, version="1.02.3", tag_name="v1.02.3")
        with self.assertRaises(ValueError):
            self.service.create_candidate(**changed)

    def test_tag_must_match_semver_version(self):
        changed = dict(self.kwargs, tag_name="release-1.2.3")
        with self.assertRaises(ValueError):
            self.service.create_candidate(**changed)

    def test_workflow_url_must_match_repository_and_run_id(self):
        changed = dict(self.kwargs)
        changed["build_provenance"] = dict(
            changed["build_provenance"],
            workflow_url="https://github.com/other/repo/actions/runs/1234")
        with self.assertRaises(ValueError):
            self.service.create_candidate(**changed)


if __name__ == "__main__":
    unittest.main()
