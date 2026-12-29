import unittest

from lab_app.agent.github_pr_event_handler import create_pull_request_sync_handler


class FakeSyncManager:
    def __init__(self):
        self.calls = []

    def sync(self, **kwargs):
        self.calls.append(kwargs)
        return {"synced": True, **kwargs}


class PullRequestEventHandlerTests(unittest.TestCase):
    def setUp(self):
        self.manager = FakeSyncManager()
        self.event = {
            "event_name": "pull_request", "tenant_id": "tenant-a",
            "repository": "acme/project", "pr_number": 12,
            "head_sha": "b" * 40,
        }

    def test_uses_approved_manifest_sha_not_webhook_sha(self):
        handler = create_pull_request_sync_handler(
            sync_manager=self.manager,
            expected_head_sha_resolver=lambda **_: "a" * 40)
        result = handler(self.event)
        self.assertTrue(result["synced"])
        self.assertEqual(self.manager.calls[0]["expected_head_sha"], "a" * 40)
        self.assertNotEqual(self.manager.calls[0]["expected_head_sha"], self.event["head_sha"])

    def test_missing_manifest_keeps_event_retryable(self):
        handler = create_pull_request_sync_handler(
            sync_manager=self.manager,
            expected_head_sha_resolver=lambda **_: None)
        with self.assertRaises(RuntimeError):
            handler(self.event)
        self.assertEqual(self.manager.calls, [])

    def test_rejects_unmapped_tenant(self):
        handler = create_pull_request_sync_handler(
            sync_manager=self.manager,
            expected_head_sha_resolver=lambda **_: "a" * 40)
        event = dict(self.event, tenant_id="")
        with self.assertRaises(PermissionError):
            handler(event)

    def test_rejects_non_pull_request_event(self):
        handler = create_pull_request_sync_handler(
            sync_manager=self.manager,
            expected_head_sha_resolver=lambda **_: "a" * 40)
        with self.assertRaises(ValueError):
            handler(dict(self.event, event_name="push"))

    def test_requires_full_manifest_sha(self):
        handler = create_pull_request_sync_handler(
            sync_manager=self.manager,
            expected_head_sha_resolver=lambda **_: "abc")
        with self.assertRaises(RuntimeError):
            handler(self.event)


if __name__ == "__main__":
    unittest.main()
