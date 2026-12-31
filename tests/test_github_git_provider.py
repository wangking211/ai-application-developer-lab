"""GitHub Git Provider tests without network access or real credentials."""
import unittest

from lab_app.agent.git_provider import GitHubGitProvider


BASE = "a" * 40
TREE = "c" * 40
COMMIT = "b" * 40
BLOB = "d" * 40


class FakeGitHubProvider(GitHubGitProvider):
    def __init__(self, *, moved=False):
        super().__init__(
            token_resolver=lambda tenant, repo: "t" * 40,
            repository_resolver=lambda tenant, repo: {
                "full_name": "acme/example", "default_branch": "main"})
        self.calls = []
        self.moved = moved

    def _request(self, *, token, method, path, payload=None, allow_404=False):
        self.calls.append((method, path, payload))
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": ("e" * 40 if self.moved else BASE)}}
        if path.endswith("/git/commits/" + BASE):
            return {"tree": {"sha": TREE}}
        if path.endswith("/git/blobs"):
            return {"sha": BLOB}
        if path.endswith("/git/trees"):
            self.tree_payload = payload
            return {"sha": "f" * 40}
        if path.endswith("/git/commits") and method == "POST":
            self.commit_payload = payload
            return {"sha": COMMIT}
        if path.endswith("/git/ref/heads/mindos/software-run/run-123"):
            return None
        if path.endswith("/git/refs"):
            self.ref_payload = payload
            return None
        if path.endswith("/pulls?state=open&head=acme:mindos/software-run/run-123&base=main"):
            return []
        if path.endswith("/pulls") and method == "POST":
            self.pr_payload = payload
            return {"number": 42, "html_url": "https://github.com/acme/example/pull/42",
                    "state": "open", "draft": True}
        raise AssertionError((method, path, payload))


class GitHubGitProviderTests(unittest.TestCase):
    def setUp(self):
        self.changes = [
            {"path": "src/app.py", "content": "print('hello')\\n", "mode": "100644"},
            {"path": "src/remove.py", "content": None, "mode": "100644"},
        ]

    def test_creates_pinned_commit_branch_and_draft_pull_request(self):
        provider = FakeGitHubProvider()
        result = provider.publish_pull_request(
            tenant_id="tenant-a", repository_id="repo-a", run_id="run-123",
            base_commit=BASE, changes=self.changes, title="Deliver feature",
            body="Reviewed SoftwareRun")
        self.assertEqual(result["commit_sha"], COMMIT)
        self.assertEqual(result["pull_request_number"], 42)
        self.assertTrue(result["draft"])
        self.assertEqual(provider.commit_payload["parents"], [BASE])
        self.assertEqual(provider.ref_payload, {
            "ref": "refs/heads/mindos/software-run/run-123", "sha": COMMIT})
        self.assertTrue(provider.pr_payload["draft"])
        self.assertEqual(provider.tree_payload["base_tree"], TREE)
        self.assertTrue(any(x["sha"] is None for x in provider.tree_payload["tree"]))

    def test_rejects_target_branch_drift_after_approval(self):
        provider = FakeGitHubProvider(moved=True)
        with self.assertRaises(PermissionError):
            provider.publish_pull_request(
                tenant_id="tenant-a", repository_id="repo-a", run_id="run-123",
                base_commit=BASE, changes=self.changes, title="Deliver feature", body="")
        self.assertEqual(len(provider.calls), 1)

    def test_rejects_unsafe_paths_and_invalid_modes(self):
        for path in ("../escape.py", ".env", "src/.ssh/key", "src\\evil.py"):
            with self.subTest(path=path), self.assertRaises((ValueError, PermissionError)):
                GitHubGitProvider._validate_changes([
                    {"path": path, "content": "x", "mode": "100644"}])
        with self.assertRaises(ValueError):
            GitHubGitProvider._validate_changes([
                {"path": "app.py", "content": "x", "mode": "120000"}])

    def test_rejects_empty_and_oversized_changes(self):
        with self.assertRaises(ValueError):
            GitHubGitProvider._validate_changes([])
        with self.assertRaises(ValueError):
            GitHubGitProvider._validate_changes([
                {"path": "large.py", "content": "x" * (256 * 1024 + 1),
                 "mode": "100644"}])


if __name__ == "__main__":
    unittest.main()
