import json
import unittest

from lab_app.agent.github_app_provider import (GitHubAPIError, GitHubAppReadProvider,
                                                   GitHubAppMergeProvider)


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, *, method, headers, body, timeout):
        self.calls.append({
            "url": url, "method": method, "headers": headers,
            "body": json.loads(body) if body else None, "timeout": timeout,
        })
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode()


class GitHubAppProviderTests(unittest.TestCase):
    def test_rest_calls_use_short_lived_installation_token_supplier(self):
        transport = FakeTransport([(200, {
            "number": 3, "head": {"sha": "a" * 40},
            "base": {"sha": "b" * 40}})])
        calls = []
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: calls.append("token") or "short-lived-token",
            transport=transport)
        pr = provider.fetch_pr("acme/project", 3)
        self.assertEqual(pr["number"], 3)
        self.assertEqual(calls, ["token"])
        self.assertEqual(transport.calls[0]["headers"]["Authorization"],
                         "Bearer short-lived-token")
        self.assertEqual(transport.calls[0]["method"], "GET")

    def test_reviews_statuses_and_workflow_runs(self):
        transport = FakeTransport([
            (200, [{"state": "APPROVED"}]),
            (200, {"statuses": [{"state": "success"}]}),
            (200, {"workflow_runs": [{"conclusion": "success"}]}),
        ])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        self.assertEqual(provider.list_reviews("acme/project", 2)[0]["state"], "APPROVED")
        self.assertEqual(provider.get_commit_status("acme/project", "a" * 40)[0]["state"], "success")
        self.assertEqual(provider.list_workflow_runs("acme/project", "a" * 40)[0]["conclusion"], "success")

    def test_graphql_review_threads_paginate(self):
        transport = FakeTransport([
            (200, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "nodes": [{"id": "thread-1", "isResolved": False}],
                "pageInfo": {"hasNextPage": True, "endCursor": "cursor-1"}
            }}}}}),
            (200, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "nodes": [{"id": "thread-2", "isResolved": True}],
                "pageInfo": {"hasNextPage": False, "endCursor": None}
            }}}}}),
        ])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        threads = provider.list_review_threads("acme/project", 2)
        self.assertEqual([x["id"] for x in threads], ["thread-1", "thread-2"])
        self.assertEqual(transport.calls[0]["method"], "POST")
        self.assertEqual(transport.calls[1]["body"]["variables"]["cursor"], "cursor-1")

    def test_reviews_follow_rest_pagination(self):
        transport = FakeTransport([
            (200, [{"id": i, "state": "COMMENTED"} for i in range(100)]),
            (200, []),
        ])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        reviews = provider.list_reviews("acme/project", 2)
        self.assertEqual(len(reviews), 100)
        self.assertIn("page=1", transport.calls[0]["url"])
        self.assertIn("page=2", transport.calls[1]["url"])

    def test_fetch_workflow_run_reads_remote_build_provenance(self):
        transport = FakeTransport([(200, {
            "id": 123, "status": "completed", "conclusion": "success",
            "head_sha": "a" * 40,
            "repository": {"full_name": "acme/project"},
        })])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        result = provider.fetch_workflow_run("acme/project", 123)
        self.assertEqual(result["head_sha"], "a" * 40)
        self.assertIn("/actions/runs/123", transport.calls[0]["url"])
        self.assertEqual(transport.calls[0]["method"], "GET")

    def test_review_thread_comment_overflow_fails_closed(self):
        transport = FakeTransport([(
            200, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "nodes": [{"id": "thread-1", "isResolved": False,
                           "comments": {"nodes": [], "pageInfo": {"hasNextPage": True}}}],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            }}}}},
        )])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        with self.assertRaises(RuntimeError):
            provider.list_review_threads("acme/project", 2)

    def test_merge_provider_uses_sha_guard_and_only_merge_endpoint(self):
        transport = FakeTransport([(200, {
            "merged": True, "sha": "b" * 40, "message": "Pull Request successfully merged"})])
        provider = GitHubAppMergeProvider(
            installation_token_provider=lambda: "merge-only-token",
            transport=transport)
        result = provider.merge_pull_request(
            "acme/project", 12, expected_head_sha="a" * 40,
            merge_method="squash")
        self.assertTrue(result["merged"])
        self.assertEqual(result["merge_commit_sha"], "b" * 40)
        call = transport.calls[0]
        self.assertEqual(call["method"], "PUT")
        self.assertTrue(call["url"].endswith("/repos/acme/project/pulls/12/merge"))
        self.assertEqual(call["body"], {"sha": "a" * 40, "merge_method": "squash"})
        self.assertEqual(call["headers"]["Authorization"], "Bearer merge-only-token")

    def test_merge_provider_rejects_invalid_sha_and_method_before_network(self):
        transport = FakeTransport([])
        provider = GitHubAppMergeProvider(
            installation_token_provider=lambda: "token", transport=transport)
        with self.assertRaises(ValueError):
            provider.merge_pull_request(
                "acme/project", 12, expected_head_sha="short")
        with self.assertRaises(ValueError):
            provider.merge_pull_request(
                "acme/project", 12, expected_head_sha="a" * 40,
                merge_method="auto")
        self.assertEqual(transport.calls, [])

    def test_rejects_bad_repo_and_sha_before_network(self):
        transport = FakeTransport([])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "token", transport=transport)
        with self.assertRaises(ValueError):
            provider.fetch_pr("../bad", 1)
        with self.assertRaises(ValueError):
            provider.get_commit_status("acme/project", "short")
        self.assertEqual(transport.calls, [])

    def test_maps_github_permission_errors_without_leaking_token(self):
        transport = FakeTransport([(403, {"message": "Resource not accessible by integration"})])
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "never-print-this-token",
            transport=transport)
        with self.assertRaises(GitHubAPIError) as error:
            provider.get_branch_protection("acme/project", "main")
        self.assertEqual(error.exception.status, 403)
        self.assertNotIn("never-print-this-token", str(error.exception))

    def test_rejects_missing_token(self):
        provider = GitHubAppReadProvider(
            installation_token_provider=lambda: "", transport=FakeTransport([]))
        with self.assertRaises(RuntimeError):
            provider.fetch_pr("acme/project", 1)


if __name__ == "__main__":
    unittest.main()
