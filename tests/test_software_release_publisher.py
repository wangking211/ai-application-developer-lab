import hashlib
import tempfile
import unittest
from pathlib import Path

from lab_app.agent.software_release_publisher import SoftwareReleasePublisher
from lab_app.agent.state_store import SQLiteStateStore


class CandidateService:
    def __init__(self):
        self.candidate = {
            "candidate_id": "rc-123", "tenant_id": "tenant-a",
            "project_id": "project-x", "version": "1.2.3",
            "channel": "stable", "tag_name": "v1.2.3",
            "content_sha256": "a" * 64,
            "source": {
                "repository": "acme/project",
                "merge_commit_sha": "b" * 40,
            },
            "release_notes": "Verified release notes.",
        }

    def get_candidate(self, *, tenant_id, candidate_id):
        if tenant_id != "tenant-a" or candidate_id != "rc-123":
            raise KeyError("candidate not found")
        return self.candidate


class GovernanceService:
    def __init__(self):
        self.approval = {
            "tenant_id": "tenant-a", "candidate_id": "rc-123",
            "candidate_content_sha256": "a" * 64,
            "approval_sha256": "c" * 64,
            "verification_id": "rv-123",
            "approver_id": "release-approver",
        }

        self.verification = {
            "tenant_id": "tenant-a", "verification_id": "rv-123",
            "candidate_id": "rc-123",
            "candidate_content_sha256": "a" * 64,
            "status": "passed",
        }

    def get_approval(self, *, tenant_id, candidate_id):
        if tenant_id != "tenant-a" or candidate_id != "rc-123":
            raise KeyError("approval not found")
        return self.approval

    def get_verification(self, *, tenant_id, verification_id):
        if tenant_id != "tenant-a" or verification_id != "rv-123":
            raise KeyError("verification not found")
        return self.verification


class ReleaseProvider:
    def __init__(self):
        self.tag = None
        self.release = None
        self.calls = []
        self.tamper_tag_after_release = False
        self.fail_release_read = False
        self.lose_tag_create_response = False
        self.lose_release_create_response = False

    def get_tag_ref(self, repository, tag_name):
        self.calls.append(("get_tag", repository, tag_name))
        return self.tag

    def create_tag_ref(self, repository, tag_name, target_commit_sha):
        self.calls.append(("create_tag", repository, tag_name, target_commit_sha))
        if self.tag is not None:
            raise RuntimeError("tag already exists")
        self.tag = {
            "ref": f"refs/tags/{tag_name}", "object_type": "commit",
            "object_sha": target_commit_sha,
        }
        if self.lose_tag_create_response:
            self.lose_tag_create_response = False
            raise RuntimeError("simulated tag create response loss")
        return self.tag

    def get_release_by_tag(self, repository, tag_name):
        self.calls.append(("get_release", repository, tag_name))
        if self.fail_release_read:
            raise RuntimeError("simulated provider read failure")
        return self.release

    def create_release(self, repository, tag_name, *, target_commit_sha,
                       name, body, prerelease):
        self.calls.append(("create_release", repository, tag_name, target_commit_sha))
        if self.release is not None:
            raise RuntimeError("release already exists")
        self.release = {
            "id": 99, "tag_name": tag_name, "name": name,
            "html_url": f"https://github.com/{repository}/releases/tag/{tag_name}",
            "draft": False, "prerelease": prerelease,
        }
        if self.tamper_tag_after_release and self.tag is not None:
            self.tag = {**self.tag, "object_sha": "d" * 40}
        if self.lose_release_create_response:
            self.lose_release_create_response = False
            raise RuntimeError("simulated release create response loss")
        return self.release


class SoftwareReleasePublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SQLiteStateStore(Path(self.temp.name) / "publisher.db")
        self.candidates = CandidateService()
        self.governance = GovernanceService()
        self.provider = ReleaseProvider()
        self.publisher = SoftwareReleasePublisher(
            candidate_service=self.candidates,
            governance_service=self.governance,
            state_store=self.store, release_provider=self.provider)

    def tearDown(self):
        self.temp.cleanup()

    def actor(self):
        return {
            "user_id": "publisher-1", "tenant_id": "tenant-a",
            "tenant_ids": ["tenant-a"], "roles": ["release_publisher"],
        }

    def publish(self):
        return self.publisher.publish(
            tenant_id="tenant-a", candidate_id="rc-123",
            actor=self.actor(), confirm_publish=True,
            reason="Approved release window.")

    def test_publish_recovers_when_tag_create_response_is_lost(self):
        self.provider.lose_tag_create_response = True
        result = self.publish()
        self.assertEqual(result["status"], "published")
        self.assertTrue(any(call[0] == "create_tag" for call in self.provider.calls))
        self.assertTrue(any(call[0] == "get_tag" for call in self.provider.calls))

    def test_publish_recovers_when_release_create_response_is_lost(self):
        self.provider.lose_release_create_response = True
        result = self.publish()
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["release_id"], 99)
        self.assertGreaterEqual(
            sum(call[0] == "get_release" for call in self.provider.calls), 2)

    def test_publish_creates_exact_tag_and_release_and_records_immutable_result(self):
        result = self.publish()
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["target_commit_sha"], "b" * 40)
        self.assertEqual(result["tag_name"], "v1.2.3")
        self.assertFalse(result["prerelease"])
        self.assertEqual(result["release_id"], 99)
        self.assertIn(("create_tag", "acme/project", "v1.2.3", "b" * 40),
                      self.provider.calls)
        self.assertIn(("create_release", "acme/project", "v1.2.3", "b" * 40),
                      self.provider.calls)
        persisted = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=result["operation_id"])
        self.assertEqual(persisted["status"], "published")

    def test_retry_reconciles_existing_remote_release_without_duplicate_create(self):
        first = self.publish()
        create_calls = [call for call in self.provider.calls
                        if call[0] in {"create_tag", "create_release"}]
        second = self.publish()
        self.assertEqual(second["operation_id"], first["operation_id"])
        self.assertEqual(
            [call for call in self.provider.calls
             if call[0] in {"create_tag", "create_release"}], create_calls)

    def test_existing_tag_pointing_to_other_commit_is_never_moved(self):
        self.provider.tag = {
            "ref": "refs/tags/v1.2.3", "object_type": "commit",
            "object_sha": "d" * 40,
        }
        with self.assertRaisesRegex(PermissionError, "will not be moved"):
            self.publish()
        self.assertFalse(any(call[0] == "create_tag" for call in self.provider.calls))
        operation_id = "rp-" + hashlib.sha256(
            "|".join(("tenant-a", "rc-123", "c" * 64)).encode()
        ).hexdigest()[:32]
        status = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=operation_id)
        self.assertEqual(status["status"], "blocked")

    def test_existing_release_with_conflicting_prerelease_metadata_is_blocked(self):
        self.provider.tag = {
            "ref": "refs/tags/v1.2.3", "object_type": "commit",
            "object_sha": "b" * 40,
        }
        self.provider.release = {
            "id": 5, "tag_name": "v1.2.3", "html_url": "https://github.com/acme/project/releases/5",
            "draft": False, "prerelease": True,
        }
        with self.assertRaisesRegex(PermissionError, "metadata conflicts"):
            self.publish()
        self.assertFalse(any(call[0] == "create_release" for call in self.provider.calls))

    def test_publication_status_exposes_latest_verified_phase(self):
        self.provider.fail_release_read = True
        with self.assertRaisesRegex(RuntimeError, "simulated provider read failure"):
            self.publish()
        operation_id = "rp-" + hashlib.sha256(
            "|".join(("tenant-a", "rc-123", "c" * 64)).encode()
        ).hexdigest()[:32]
        status = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=operation_id)
        self.assertEqual(status["status"], "needs_reconciliation")
        self.assertEqual(status["latest_phase"], "needs-reconciliation")
        self.assertGreaterEqual(status["event_count"], 1)

    def test_provider_permission_failure_is_recorded_as_rejected(self):
        class ForbiddenError(RuntimeError):
            status = 403
        self.provider.get_tag_ref = lambda *args: (_ for _ in ()).throw(
            ForbiddenError("sensitive provider response must not be persisted"))
        with self.assertRaises(ForbiddenError):
            self.publish()
        operation_id = "rp-" + hashlib.sha256(
            "|".join(("tenant-a", "rc-123", "c" * 64)).encode()
        ).hexdigest()[:32]
        status = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=operation_id)
        self.assertEqual(status["status"], "provider_rejected")
        event = self.store.get(
            tenant_id="tenant-a",
            namespace=SoftwareReleasePublisher.EVENT_NAMESPACE,
            record_id=f"{operation_id}:provider-rejected")
        self.assertEqual(event["payload"]["http_status"], 403)
        self.assertNotIn("sensitive provider response", str(event))

    def test_provider_rate_limit_is_marked_for_reconciliation(self):
        class RateLimitError(RuntimeError):
            status = 429
        self.provider.get_tag_ref = lambda *args: (_ for _ in ()).throw(
            RateLimitError("rate limited"))
        with self.assertRaises(RateLimitError):
            self.publish()
        operation_id = "rp-" + hashlib.sha256(
            "|".join(("tenant-a", "rc-123", "c" * 64)).encode()
        ).hexdigest()[:32]
        status = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=operation_id)
        self.assertEqual(status["status"], "needs_reconciliation")

    def test_provider_validation_failure_is_marked_rejected(self):
        class ValidationError(RuntimeError):
            status = 422
        self.provider.get_tag_ref = lambda *args: (_ for _ in ()).throw(
            ValidationError("invalid request"))
        with self.assertRaises(ValidationError):
            self.publish()
        operation_id = "rp-" + hashlib.sha256(
            "|".join(("tenant-a", "rc-123", "c" * 64)).encode()
        ).hexdigest()[:32]
        status = self.publisher.get_publication(
            tenant_id="tenant-a", operation_id=operation_id)
        self.assertEqual(status["status"], "provider_rejected")

    def test_publisher_rechecks_tag_after_release_creation(self):
        self.provider.tamper_tag_after_release = True
        with self.assertRaisesRegex(PermissionError, "no longer points"):
            self.publish()

    def test_publisher_rejects_noncanonical_release_url_host(self):
        original = self.provider.create_release
        def create_release(*args, **kwargs):
            result = original(*args, **kwargs)
            self.provider.release["html_url"] = "https://github.com.evil.example/acme/project/releases/tag/v1.2.3"
            return result
        self.provider.create_release = create_release
        with self.assertRaisesRegex(PermissionError, "metadata conflicts"):
            self.publish()

    def test_release_approval_must_match_current_candidate_fingerprint(self):
        self.governance.approval["candidate_content_sha256"] = "f" * 64
        with self.assertRaisesRegex(PermissionError, "matching independent"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_rejects_failed_verification_before_github_calls(self):
        self.governance.verification["status"] = "failed"
        with self.assertRaisesRegex(PermissionError, "matching passed release verification"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_rejects_verification_for_another_candidate(self):
        self.governance.verification["candidate_id"] = "rc-other"
        with self.assertRaisesRegex(PermissionError, "matching passed release verification"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_rejects_stale_verification_fingerprint(self):
        self.governance.verification["candidate_content_sha256"] = "f" * 64
        with self.assertRaisesRegex(PermissionError, "matching passed release verification"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_rejects_cross_tenant_verification(self):
        self.governance.verification["tenant_id"] = "tenant-other"
        with self.assertRaisesRegex(PermissionError, "matching passed release verification"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_requires_approval_verification_reference(self):
        self.governance.approval.pop("verification_id")
        with self.assertRaisesRegex(PermissionError, "must reference a verification record"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publisher_must_be_distinct_from_release_approver_and_have_role(self):
        actor = self.actor()
        actor["user_id"] = "release-approver"
        with self.assertRaisesRegex(PermissionError, "different from the release approver"):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=actor, confirm_publish=True, reason="Approved.")
        actor = self.actor()
        actor["roles"] = ["admin"]
        with self.assertRaisesRegex(PermissionError, "release_publisher"):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=actor, confirm_publish=True, reason="Approved.")

    def test_publisher_rejects_actor_without_tenant_membership(self):
        actor = self.actor()
        actor["tenant_ids"] = ["tenant-b"]
        with self.assertRaisesRegex(PermissionError, "not authorized for this tenant"):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=actor, confirm_publish=True, reason="Approved.")
        self.assertEqual(self.provider.calls, [])

    def test_publisher_rejects_malformed_roles_claim(self):
        actor = self.actor()
        actor["roles"] = "release_publisher"
        with self.assertRaisesRegex(PermissionError, "roles are invalid"):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=actor, confirm_publish=True, reason="Approved.")
        self.assertEqual(self.provider.calls, [])

    def test_platform_admin_can_publish_across_tenant_scope(self):
        actor = {
            "user_id": "platform-release-admin",
            "is_platform_admin": True,
            "roles": [],
            "tenant_ids": [],
        }
        result = self.publisher.publish(
            tenant_id="tenant-a", candidate_id="rc-123",
            actor=actor, confirm_publish=True, reason="Platform release approval.")
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["published_by"], "platform-release-admin")

    def test_publisher_rejects_blank_trusted_identity(self):
        actor = self.actor()
        actor["user_id"] = " "
        actor.pop("sub", None)
        with self.assertRaisesRegex(PermissionError, "trusted publisher identity"):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=actor, confirm_publish=True, reason="Approved.")
        self.assertEqual(self.provider.calls, [])

    def test_publish_aborts_before_github_when_lease_renewal_is_lost(self):
        self.store.renew_lease = lambda **kwargs: False
        with self.assertRaisesRegex(RuntimeError, "lease was lost"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publish_rejects_when_another_worker_holds_candidate_lease(self):
        lease = self.store.acquire_lease(
            tenant_id="tenant-a",
            namespace=SoftwareReleasePublisher.LEASE_NAMESPACE,
            lease_key="rc-123", owner_id="other-worker", ttl_seconds=60)
        self.assertIsNotNone(lease)
        with self.assertRaisesRegex(RuntimeError, "already in progress"):
            self.publish()
        self.assertEqual(self.provider.calls, [])

    def test_publish_releases_lease_after_provider_failure(self):
        self.provider.fail_release_read = True
        with self.assertRaisesRegex(RuntimeError, "simulated provider read failure"):
            self.publish()
        self.provider.fail_release_read = False
        result = self.publish()
        self.assertEqual(result["status"], "published")

    def test_publish_requires_explicit_confirmation(self):
        with self.assertRaises(ValueError):
            self.publisher.publish(
                tenant_id="tenant-a", candidate_id="rc-123",
                actor=self.actor(), confirm_publish=False, reason="Approved.")
        self.assertEqual(self.provider.calls, [])

    def test_prerelease_channel_sets_github_prerelease_flag(self):
        self.candidates.candidate["channel"] = "rc"
        self.candidates.candidate["version"] = "1.3.0-rc.1"
        self.candidates.candidate["tag_name"] = "v1.3.0-rc.1"
        result = self.publish()
        self.assertTrue(result["prerelease"])
