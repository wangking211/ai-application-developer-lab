import tempfile
import unittest
from pathlib import Path

from lab_app.agent.software_release_publisher import SoftwareReleasePublisher
from lab_app.agent.software_release_reconciliation import SoftwareReleaseReconciliationService
from lab_app.agent.state_store import SQLiteStateStore


class CandidateService:
    def get_candidate(self, *, tenant_id, candidate_id):
        return {
            "candidate_id": candidate_id, "tenant_id": tenant_id,
            "content_sha256": "a" * 64,
        }


class GovernanceService:
    def get_approval(self, *, tenant_id, candidate_id):
        return {
            "tenant_id": tenant_id, "candidate_id": candidate_id,
            "candidate_content_sha256": "a" * 64,
            "approval_sha256": "c" * 64, "approver_id": "approver",
        }


class ReadOnlyReleaseProvider:
    def __init__(self):
        self.tag = None
        self.release = None
        self.calls = []

    def get_tag_ref(self, repository, tag_name):
        self.calls.append(("get_tag", repository, tag_name))
        return self.tag

    def get_release_by_tag(self, repository, tag_name):
        self.calls.append(("get_release", repository, tag_name))
        return self.release

    def create_tag_ref(self, *args, **kwargs):
        raise AssertionError("reconciliation must never create or move tags")

    def create_release(self, *args, **kwargs):
        raise AssertionError("reconciliation must never create releases")


class SoftwareReleaseReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "reconcile.db")
        self.provider = ReadOnlyReleaseProvider()
        self.publisher = SoftwareReleasePublisher(
            candidate_service=CandidateService(),
            governance_service=GovernanceService(),
            state_store=self.store, release_provider=self.provider)
        self.operation_id = "rp-operation-123"
        self.operation = {
            "operation_id": self.operation_id, "tenant_id": "tenant-a",
            "candidate_id": "rc-123", "candidate_content_sha256": "a" * 64,
            "approval_sha256": "c" * 64, "repository": "acme/project",
            "tag_name": "v1.2.3", "target_commit_sha": "b" * 40,
            "version": "1.2.3", "channel": "stable", "prerelease": False,
            "requested_by": "publisher",
        }
        self.store.claim_once(
            tenant_id="tenant-a", namespace=self.publisher.OPERATION_NAMESPACE,
            record_id=self.operation_id, payload=self.operation,
            idempotency_key="test-operation")
        self.service = SoftwareReleaseReconciliationService(
            publisher=self.publisher, state_store=self.store,
            release_provider=self.provider)

    def tearDown(self):
        self.temp.cleanup()

    def valid_tag(self):
        return {
            "ref": "refs/tags/v1.2.3", "object_type": "commit",
            "object_sha": "b" * 40,
        }

    def valid_release(self):
        return {
            "id": 77, "tag_name": "v1.2.3", "name": "1.2.3",
            "html_url": "https://github.com/acme/project/releases/tag/v1.2.3",
            "draft": False, "prerelease": False,
        }

    def reconcile(self):
        return self.service.reconcile(
            tenant_id="tenant-a", operation_id=self.operation_id,
            requested_by="operator")

    def test_missing_tag_is_retryable_and_reconciliation_is_read_only(self):
        result = self.reconcile()
        self.assertEqual(result["status"], "tag_missing")
        self.assertEqual([x[0] for x in self.provider.calls], ["get_tag", "get_release"])

    def test_orphan_release_without_tag_is_blocked_not_retryable(self):
        self.provider.release = self.valid_release()
        result = self.reconcile()
        self.assertEqual(result["status"], "blocked")
        self.assertIn("without its required tag", result["reason"])

    def test_tag_without_release_is_reported_as_release_missing(self):
        self.provider.tag = self.valid_tag()
        result = self.reconcile()
        self.assertEqual(result["status"], "release_missing")
        self.assertEqual([x[0] for x in self.provider.calls], ["get_tag", "get_release"])

    def test_exact_remote_state_recovers_lost_published_receipt(self):
        self.provider.tag = self.valid_tag()
        self.provider.release = self.valid_release()
        result = self.reconcile()
        self.assertEqual(result["status"], "published")
        self.assertTrue(result["publication_receipt_recovered"])
        receipt = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=self.operation_id)
        self.assertEqual(receipt["status"], "published")
        self.assertTrue(receipt["recovered_by_reconciliation"])

    def test_conflicting_tag_is_blocked_without_mutation(self):
        self.provider.tag = {
            "ref": "refs/tags/v1.2.3", "object_type": "commit",
            "object_sha": "d" * 40,
        }
        result = self.reconcile()
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["target_commit_sha"], "b" * 40)

    def test_missing_remote_release_after_publication_is_drifted(self):
        self.provider.tag = self.valid_tag()
        self.publisher._event(
            tenant_id="tenant-a", operation_id=self.operation_id,
            phase="published", payload={"status": "published"})
        result = self.reconcile()
        self.assertEqual(result["status"], "drifted")
        self.assertIn("missing", result["reason"])

    def test_reconciliation_snapshot_is_idempotent(self):
        first = self.reconcile()
        second = self.reconcile()
        self.assertEqual(first["reconciliation_id"], second["reconciliation_id"])
        stored = self.service.get_reconciliation(
            tenant_id="tenant-a",
            reconciliation_id=first["reconciliation_id"])
        self.assertEqual(stored["status"], "tag_missing")


if __name__ == "__main__":
    unittest.main()
