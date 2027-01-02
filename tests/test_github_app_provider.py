import json
import unittest

from lab_app.agent.github_app_provider import (GitHubAPIError, GitHubAppReadProvider,
                                                   GitHubAppMergeProvider, GitHubAppReleaseProvider,
                                                   AllowlistedGitHubAppReleaseProvider)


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

    def test_release_provider_creates_lightweight_tag_and_release_with_release_app_token(self):
        target = "a" * 40
        transport = FakeTransport([
            (201, {"ref": "refs/tags/v1.2.3",
                   "object": {"type": "commit", "sha": target},
                   "url": "https://api.github.com/repos/acme/project/git/refs/tags/v1.2.3"}),
            (201, {"id": 77, "tag_name": "v1.2.3", "name": "v1.2.3",
                   "html_url": "https://github.com/acme/project/releases/tag/v1.2.3",
                   "draft": False, "prerelease": False, "target_commitish": target}),
        ])
        provider = GitHubAppReleaseProvider(
            installation_token_provider=lambda: "release-only-token",
            transport=transport)
        tag = provider.create_tag_ref("acme/project", "v1.2.3", target)
        release = provider.create_release(
            "acme/project", "v1.2.3", target_commit_sha=target,
            name="v1.2.3", body="Release notes", prerelease=False)
        self.assertEqual(tag["object_sha"], target)
        self.assertEqual(release["id"], 77)
        self.assertEqual(transport.calls[0]["method"], "POST")
        self.assertEqual(transport.calls[0]["body"], {
            "ref": "refs/tags/v1.2.3", "sha": target})
        self.assertEqual(transport.calls[1]["method"], "POST")
        self.assertEqual(transport.calls[1]["body"]["target_commitish"], target)
        self.assertEqual(transport.calls[1]["body"]["prerelease"], False)
        self.assertEqual(transport.calls[0]["headers"]["Authorization"],
                         "Bearer release-only-token")

    def test_release_provider_reads_existing_tag_and_release(self):
        target = "b" * 40
        transport = FakeTransport([
            (200, {"ref": "refs/tags/v2.0.0",
                   "object": {"type": "commit", "sha": target}}),
            (200, {"id": 88, "tag_name": "v2.0.0", "name": "v2.0.0",
                   "html_url": "https://github.com/acme/project/releases/tag/v2.0.0",
                   "draft": False, "prerelease": True, "target_commitish": target}),
        ])
        provider = GitHubAppReleaseProvider(
            installation_token_provider=lambda: "token", transport=transport)
        tag = provider.get_tag_ref("acme/project", "v2.0.0")
        release = provider.get_release_by_tag("acme/project", "v2.0.0")
        self.assertEqual(tag["object_sha"], target)
        self.assertTrue(release["prerelease"])
        self.assertIn("/git/ref/tags/v2.0.0", transport.calls[0]["url"])
        self.assertIn("/releases/tags/v2.0.0", transport.calls[1]["url"])

    def test_release_provider_maps_missing_tag_and_release_to_none(self):
        transport = FakeTransport([
            (404, {"message": "Not Found"}),
            (404, {"message": "Not Found"}),
        ])
        provider = GitHubAppReleaseProvider(
            installation_token_provider=lambda: "token", transport=transport)
        self.assertIsNone(provider.get_tag_ref("acme/project", "v1.0.0"))
        self.assertIsNone(provider.get_release_by_tag("acme/project", "v1.0.0"))

    def test_release_provider_rejects_mismatched_tag_creation_response(self):
        transport = FakeTransport([
            (201, {"ref": "refs/tags/v1.0.0",
                   "object": {"type": "commit", "sha": "b" * 40}}),
        ])
        provider = GitHubAppReleaseProvider(
            installation_token_provider=lambda: "token", transport=transport)
        with self.assertRaisesRegex(RuntimeError, "lightweight tag target"):
            provider.create_tag_ref("acme/project", "v1.0.0", "a" * 40)

    def test_release_provider_rejects_invalid_inputs_before_network(self):
        transport = FakeTransport([])
        provider = GitHubAppReleaseProvider(
            installation_token_provider=lambda: "token", transport=transport)
        with self.assertRaises(ValueError):
            provider.create_tag_ref("acme/project", "../v1.0.0", "a" * 40)
        with self.assertRaises(ValueError):
            provider.create_tag_ref("acme/project", "v1.0.0", "short")
        with self.assertRaises(ValueError):
            provider.create_release(
                "acme/project", "v1.0.0", target_commit_sha="a" * 40,
                name="release", body="notes", prerelease="false")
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


class AllowlistedReleaseProviderTests(unittest.TestCase):
    def test_rejects_repository_outside_trusted_allowlist_before_http(self):
        transport = FakeTransport([])
        provider = AllowlistedGitHubAppReleaseProvider(
            installation_token_provider=lambda: "token",
            transport=transport,
            allowed_repositories={"acme/lab005-release-acceptance"},
        )
        with self.assertRaisesRegex(PermissionError, "not installed for this repository"):
            provider.get_tag_ref("acme/production", "0.0.0-test")
        self.assertEqual(transport.calls, [])

    def test_rejects_empty_or_malformed_allowlist(self):
        with self.assertRaisesRegex(ValueError, "non-empty trusted"):
            AllowlistedGitHubAppReleaseProvider(
                installation_token_provider=lambda: "token",
                transport=FakeTransport([]),
                allowed_repositories=set(),
            )
        with self.assertRaisesRegex(ValueError, "safe owner/name"):
            AllowlistedGitHubAppReleaseProvider(
                installation_token_provider=lambda: "token",
                transport=FakeTransport([]),
                allowed_repositories={"acme/../production"},
            )

    def test_allowlisted_repository_can_read_tag(self):
        transport = FakeTransport([(200, {
            "ref": "refs/tags/0.0.0-test",
            "object": {"type": "commit", "sha": "a" * 40},
        })])
        provider = AllowlistedGitHubAppReleaseProvider(
            installation_token_provider=lambda: "token",
            transport=transport,
            allowed_repositories={"acme/lab005-release-acceptance"},
        )
        result = provider.get_tag_ref("acme/lab005-release-acceptance", "0.0.0-test")
        self.assertEqual(result["object_sha"], "a" * 40)
        self.assertIn("/repos/acme/lab005-release-acceptance/", transport.calls[0]["url"])

    def test_release_adapter_does_not_expose_unsupported_mutations(self):
        provider = AllowlistedGitHubAppReleaseProvider(
            installation_token_provider=lambda: "token",
            transport=FakeTransport([]),
            allowed_repositories={"acme/lab005-release-acceptance"},
        )
        for name in ("update_tag_ref", "delete_tag_ref", "push_branch",
                     "merge_pull_request", "upload_release_asset",
                     "create_deployment", "dispatch_workflow"):
            self.assertFalse(hasattr(provider, name), name)


if __name__ == "__main__":
    unittest.main()
