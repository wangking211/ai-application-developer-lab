"""LAB-005H-02: GitHub App REST/GraphQL read provider.

Inject an installation-token supplier and HTTP transport from trusted server
bootstrap code. Never place App private keys or installation tokens in Agent
tool arguments, SQLite state, logs, or repository files.
"""
from __future__ import annotations

import json
import re
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class GitHubAPIError(RuntimeError):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(f"GitHub API request failed ({status}): {message[:500]}")


class GitHubAppReadProvider:
    API_ROOT = "https://api.github.com"
    GRAPHQL_URL = "https://api.github.com/graphql"

    def __init__(self, *, installation_token_provider: Callable[[], str],
                 transport=None, api_root: str = API_ROOT,
                 graphql_url: str = GRAPHQL_URL, timeout_seconds: int = 15):
        if not callable(installation_token_provider):
            raise ValueError("installation_token_provider is required")
        if timeout_seconds < 1 or timeout_seconds > 60:
            raise ValueError("timeout_seconds must be between 1 and 60")
        self._token_provider = installation_token_provider
        self._transport = transport or self._urlopen_transport
        self.api_root = api_root.rstrip("/")
        self.graphql_url = graphql_url
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _urlopen_transport(url: str, *, method: str, headers: dict,
                           body: bytes | None, timeout: int):
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.status, response.read(4 * 1024 * 1024 + 1)
        except HTTPError as exc:
            return exc.code, exc.read(64 * 1024)
        except (URLError, TimeoutError) as exc:
            raise RuntimeError("GitHub API transport unavailable") from exc

    @staticmethod
    def _repository(repository: str) -> str:
        if not isinstance(repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository
        ) or any(part in {".", ".."} for part in repository.split("/")):
            raise ValueError("repository must be a safe owner/name identifier")
        return repository

    def _request(self, url: str, *, method: str = "GET", payload=None):
        token = self._token_provider()
        if not isinstance(token, str) or not token.strip():
            raise RuntimeError("GitHub App installation token is unavailable")
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "AI-Application-Developer-Lab",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, raw = self._transport(
            url, method=method, headers=headers, body=body,
            timeout=self.timeout_seconds)
        if len(raw) > 4 * 1024 * 1024:
            raise RuntimeError("GitHub API response exceeds 4 MiB")
        try:
            result = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("GitHub API returned invalid JSON") from exc
        if status < 200 or status >= 300:
            message = result.get("message", "unknown error") if isinstance(result, dict) else "unknown error"
            raise GitHubAPIError(status, str(message))
        return result

    def fetch_pr(self, repository: str, pr_number: int) -> dict:
        repository = self._repository(repository)
        if not isinstance(pr_number, int) or pr_number < 1:
            raise ValueError("pr_number must be positive")
        return self._request(f"{self.api_root}/repos/{repository}/pulls/{pr_number}")

    def list_reviews(self, repository: str, pr_number: int) -> list[dict]:
        repository = self._repository(repository)
        if not isinstance(pr_number, int) or pr_number < 1:
            raise ValueError("pr_number must be positive")
        reviews = []
        for page in range(1, 11):
            data = self._request(
                f"{self.api_root}/repos/{repository}/pulls/{pr_number}/reviews?per_page=100&page={page}")
            if not isinstance(data, list):
                raise RuntimeError("GitHub review response is invalid")
            reviews.extend(data)
            if len(data) < 100:
                return reviews
        raise RuntimeError("GitHub review history exceeds the supported pagination limit")

    def list_review_threads(self, repository: str, pr_number: int) -> list[dict]:
        repository = self._repository(repository)
        owner, name = repository.split("/", 1)
        query = """
        query($owner:String!, $name:String!, $number:Int!, $cursor:String) {
          repository(owner:$owner, name:$name) {
            pullRequest(number:$number) {
              reviewThreads(first:100, after:$cursor) {
                nodes { id isResolved path line startLine comments(first:100) {
                  nodes { id body author { login } createdAt }
                  pageInfo { hasNextPage }
                } }
                pageInfo { hasNextPage endCursor }
              }
            }
          }
        }"""
        cursor = None
        threads = []
        while True:
            data = self._request(
                self.graphql_url, method="POST",
                payload={"query": query, "variables": {
                    "owner": owner, "name": name, "number": pr_number,
                    "cursor": cursor}})
            if data.get("errors"):
                raise RuntimeError("GitHub GraphQL review thread query failed")
            try:
                connection = data["data"]["repository"]["pullRequest"]["reviewThreads"]
            except (KeyError, TypeError) as exc:
                raise RuntimeError("GitHub GraphQL response omitted review threads") from exc
            page_threads = connection.get("nodes") or []
            for thread in page_threads:
                comment_page = ((thread.get("comments") or {}).get("pageInfo") or {})
                if comment_page.get("hasNextPage"):
                    raise RuntimeError("a review thread exceeds the supported comment limit")
            threads.extend(page_threads)
            page = connection.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return threads
            cursor = page.get("endCursor")
            if not cursor:
                raise RuntimeError("GitHub GraphQL pagination cursor is missing")

    def get_commit_status(self, repository: str, commit_sha: str) -> list[dict]:
        repository = self._repository(repository)
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
            raise ValueError("commit_sha must be a full 40-character SHA")
        data = self._request(
            f"{self.api_root}/repos/{repository}/commits/{commit_sha}/status")
        return data.get("statuses") or []

    def list_workflow_runs(self, repository: str, commit_sha: str) -> list[dict]:
        repository = self._repository(repository)
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
            raise ValueError("commit_sha must be a full 40-character SHA")
        data = self._request(
            f"{self.api_root}/repos/{repository}/actions/runs?head_sha={commit_sha}&per_page=100")
        return data.get("workflow_runs") or []

    def fetch_workflow_run(self, repository: str, workflow_run_id: int) -> dict:
        """Fetch an Actions run as independent build provenance evidence."""
        repository = self._repository(repository)
        if type(workflow_run_id) is not int or workflow_run_id < 1:
            raise ValueError("workflow_run_id must be a positive integer")
        result = self._request(
            f"{self.api_root}/repos/{repository}/actions/runs/{workflow_run_id}")
        if not isinstance(result, dict):
            raise RuntimeError("GitHub workflow run response is invalid")
        return result

    def get_branch_protection(self, repository: str, branch: str) -> dict:
        repository = self._repository(repository)
        if not isinstance(branch, str) or not branch.strip() or "/" in branch and branch.startswith("-"):
            raise ValueError("branch is invalid")
        from urllib.parse import quote
        return self._request(
            f"{self.api_root}/repos/{repository}/branches/{quote(branch, safe='')}/protection")




class GitHubAppReleaseProvider(GitHubAppReadProvider):
    """Dedicated GitHub Release App adapter.

    Its only write operations create a lightweight tag ref and a GitHub
    Release. It deliberately exposes no update, delete, push, merge, workflow,
    deployment or repository-administration operation. Configure its token
    supplier from a separately permissioned Release App installation.
    """

    TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
    SHA_RE = re.compile(r"^[0-9a-f]{40}$")

    @classmethod
    def _tag_name(cls, tag_name: str) -> str:
        if (not isinstance(tag_name, str) or not cls.TAG_RE.fullmatch(tag_name)
                or tag_name in {".", ".."} or ".." in tag_name
                or tag_name.endswith(".") or tag_name.endswith(".lock")
                or "@{" in tag_name):
            raise ValueError("tag_name is not a safe immutable release tag")
        return tag_name

    @classmethod
    def _target_sha(cls, target_commit_sha: str) -> str:
        if not isinstance(target_commit_sha, str) or not cls.SHA_RE.fullmatch(target_commit_sha):
            raise ValueError("target_commit_sha must be a full lowercase 40-character SHA")
        return target_commit_sha

    @staticmethod
    def _not_found_as_none(call):
        try:
            return call()
        except GitHubAPIError as exc:
            if exc.status == 404:
                return None
            raise

    def get_tag_ref(self, repository: str, tag_name: str) -> dict | None:
        repository = self._repository(repository)
        tag_name = self._tag_name(tag_name)
        from urllib.parse import quote
        data = self._not_found_as_none(lambda: self._request(
            f"{self.api_root}/repos/{repository}/git/ref/tags/{quote(tag_name, safe='')}"))
        if data is None:
            return None
        if not isinstance(data, dict):
            raise RuntimeError("GitHub tag ref response is invalid")
        obj = data.get("object") or {}
        if not isinstance(obj, dict):
            raise RuntimeError("GitHub tag object response is invalid")
        return {
            "ref": data.get("ref"),
            "object_type": obj.get("type"),
            "object_sha": obj.get("sha"),
            "url": data.get("url"),
        }

    def create_tag_ref(self, repository: str, tag_name: str,
                       target_commit_sha: str) -> dict:
        repository = self._repository(repository)
        tag_name = self._tag_name(tag_name)
        target_commit_sha = self._target_sha(target_commit_sha)
        result = self._request(
            f"{self.api_root}/repos/{repository}/git/refs",
            method="POST",
            payload={"ref": f"refs/tags/{tag_name}", "sha": target_commit_sha},
        )
        if not isinstance(result, dict):
            raise RuntimeError("GitHub create-tag response is invalid")
        obj = result.get("object") or {}
        if (result.get("ref") != f"refs/tags/{tag_name}"
                or not isinstance(obj, dict)
                or obj.get("type") != "commit"
                or obj.get("sha") != target_commit_sha):
            raise RuntimeError("GitHub did not confirm the requested lightweight tag target")
        return {
            "ref": result["ref"], "object_type": obj["type"],
            "object_sha": obj["sha"], "url": result.get("url"),
        }

    def get_release_by_tag(self, repository: str, tag_name: str) -> dict | None:
        repository = self._repository(repository)
        tag_name = self._tag_name(tag_name)
        from urllib.parse import quote
        data = self._not_found_as_none(lambda: self._request(
            f"{self.api_root}/repos/{repository}/releases/tags/{quote(tag_name, safe='')}"))
        if data is None:
            return None
        if not isinstance(data, dict):
            raise RuntimeError("GitHub release response is invalid")
        return self._release_snapshot(data)

    @staticmethod
    def _release_snapshot(data: dict) -> dict:
        return {
            "id": data.get("id"),
            "tag_name": data.get("tag_name"),
            "name": data.get("name"),
            "html_url": data.get("html_url"),
            "draft": data.get("draft"),
            "prerelease": data.get("prerelease"),
            "target_commitish": data.get("target_commitish"),
        }

    def create_release(self, repository: str, tag_name: str, *,
                       target_commit_sha: str, name: str, body: str,
                       prerelease: bool) -> dict:
        repository = self._repository(repository)
        tag_name = self._tag_name(tag_name)
        target_commit_sha = self._target_sha(target_commit_sha)
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise ValueError("release name must contain 1 to 200 characters")
        if not isinstance(body, str) or not body.strip() or len(body) > 125000:
            raise ValueError("release body must contain 1 to 125000 characters")
        if type(prerelease) is not bool:
            raise ValueError("prerelease must be a boolean")
        data = self._request(
            f"{self.api_root}/repos/{repository}/releases",
            method="POST",
            payload={
                "tag_name": tag_name,
                "target_commitish": target_commit_sha,
                "name": name.strip(),
                "body": body,
                "draft": False,
                "prerelease": prerelease,
                "generate_release_notes": False,
            },
        )
        if not isinstance(data, dict):
            raise RuntimeError("GitHub create-release response is invalid")
        snapshot = self._release_snapshot(data)
        if (type(snapshot["id"]) is not int or snapshot["id"] < 1
                or snapshot["tag_name"] != tag_name
                or snapshot["draft"] is not False
                or snapshot["prerelease"] is not prerelease
                or not isinstance(snapshot["html_url"], str)
                or not snapshot["html_url"].startswith("https://github.com/")):
            raise RuntimeError("GitHub did not confirm the requested release metadata")
        return snapshot


class AllowlistedGitHubAppReleaseProvider(GitHubAppReleaseProvider):
    """Release-only adapter that rejects repositories outside a trusted allowlist.

    The allowlist must be supplied by trusted server bootstrap configuration,
    never by an Agent request or repository content. This wrapper deliberately
    retains only the four Tag/Release operations exposed by its parent.
    """

    def __init__(self, *, allowed_repositories: set[str], **kwargs):
        if not isinstance(allowed_repositories, (set, frozenset)) or not allowed_repositories:
            raise ValueError("a non-empty trusted release repository allowlist is required")
        normalized = set()
        for repository in allowed_repositories:
            normalized.add(self._repository(repository))
        self._allowed_repositories = frozenset(normalized)
        super().__init__(**kwargs)

    def _allowed_repository(self, repository: str) -> str:
        repository = self._repository(repository)
        if repository not in self._allowed_repositories:
            raise PermissionError("GitHub Release App is not installed for this repository")
        return repository

    def get_tag_ref(self, repository: str, tag_name: str) -> dict | None:
        return super().get_tag_ref(self._allowed_repository(repository), tag_name)

    def create_tag_ref(self, repository: str, tag_name: str,
                       target_commit_sha: str) -> dict:
        return super().create_tag_ref(
            self._allowed_repository(repository), tag_name, target_commit_sha)

    def get_release_by_tag(self, repository: str, tag_name: str) -> dict | None:
        return super().get_release_by_tag(self._allowed_repository(repository), tag_name)

    def create_release(self, repository: str, tag_name: str, *,
                       target_commit_sha: str, name: str, body: str,
                       prerelease: bool) -> dict:
        return super().create_release(
            self._allowed_repository(repository), tag_name,
            target_commit_sha=target_commit_sha, name=name, body=body,
            prerelease=prerelease)


class GitHubAppMergeProvider(GitHubAppReadProvider):
    """Dedicated least-privilege adapter for an explicitly approved PR merge.

    Configure this installation-token supplier with pull_requests:write only
    for repositories in scope. Agent Nodes must never receive this adapter.
    All other write operations (push, review dismissal, deployment) are absent.
    """

    def merge_pull_request(self, repository: str, pr_number: int, *,
                           expected_head_sha: str,
                           merge_method: str = "squash") -> dict:
        repository = self._repository(repository)
        if type(pr_number) is not int or pr_number < 1:
            raise ValueError("pr_number must be positive")
        if not isinstance(expected_head_sha, str) or not re.fullmatch(
                r"[0-9a-f]{40}", expected_head_sha):
            raise ValueError("expected_head_sha must be a full lowercase SHA")
        if merge_method not in {"squash", "merge", "rebase"}:
            raise ValueError("merge_method is not supported")
        result = self._request(
            f"{self.api_root}/repos/{repository}/pulls/{pr_number}/merge",
            method="PUT",
            payload={"sha": expected_head_sha, "merge_method": merge_method},
        )
        if not isinstance(result, dict) or result.get("merged") is not True:
            raise RuntimeError("GitHub did not confirm that the pull request was merged")
        merge_sha = result.get("sha")
        if not isinstance(merge_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", merge_sha):
            raise RuntimeError("GitHub merge response omitted a verifiable merge SHA")
        return {
            "merged": True, "merge_commit_sha": merge_sha,
            "message": str(result.get("message") or "")[:500],
            "merge_method": merge_method,
        }
