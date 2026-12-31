"""Provider-neutral Git publication with a GitHub REST implementation.

Credentials are resolved at request time and are never persisted in SoftwareRun
records. The provider publishes only an explicitly reviewed change set.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Protocol


MAX_FILES = 256
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 256 * 1024
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
RUN_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


class GitProvider(Protocol):
    def publish_pull_request(self, *, tenant_id: str, repository_id: str,
                             run_id: str, base_commit: str, base_branch: str | None = None,
                             changes: list[dict], title: str,
                             body: str) -> dict: ...


class GitHubGitProvider:
    """Create an immutable Git commit, deterministic branch and draft PR.

    token_resolver(tenant_id, repository_id) must return a short-lived GitHub
    App installation token or a narrowly scoped fine-grained token.
    repository_resolver(...) must return {'full_name': 'owner/repo',
    'default_branch': 'main'}. No arbitrary remote URL is accepted.
    """

    def __init__(self, *, token_resolver, repository_resolver,
                 timeout: int = 20, api_base: str = "https://api.github.com"):
        if not callable(token_resolver) or not callable(repository_resolver):
            raise ValueError("credential and repository resolvers are required")
        if not isinstance(timeout, int) or not 1 <= timeout <= 120:
            raise ValueError("timeout must be between 1 and 120 seconds")
        if api_base != "https://api.github.com":
            raise ValueError("only the canonical GitHub API host is supported")
        self.token_resolver = token_resolver
        self.repository_resolver = repository_resolver
        self.timeout = timeout

    def _request(self, *, token: str, method: str, path: str,
                 payload: dict | None = None, allow_404: bool = False):
        if not isinstance(path, str) or not path.startswith("/repos/") or ".." in path:
            raise ValueError("invalid GitHub API path")
        if not isinstance(token, str) or len(token) < 20 or any(c.isspace() for c in token):
            raise PermissionError("GitHub credential is unavailable")
        body = None if payload is None else json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        request = urllib.request.Request(
            "https://api.github.com" + path, data=body, method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "MindOS-Software-Team",
                **({"Content-Type": "application/json"} if body is not None else {}),
            })
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise RuntimeError("GitHub API response exceeds limit")
                if response.status == 204 or not raw:
                    return None
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return None
            # Do not include response bodies or request headers: either can
            # contain repository metadata or sensitive provider diagnostics.
            raise RuntimeError("GitHub API request failed (" + str(exc.code) + ")") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
            raise RuntimeError("GitHub API request outcome is uncertain") from None

    @staticmethod
    def _validate_changes(changes: list[dict]) -> list[dict]:
        if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_FILES:
            raise ValueError("publication requires a bounded non-empty change set")
        normalized, seen, total = [], set(), 0
        for item in changes:
            if not isinstance(item, dict) or set(item) != {"path", "content", "mode"}:
                raise ValueError("invalid publication change entry")
            path, content, mode = item["path"], item["content"], item["mode"]
            if (not isinstance(path, str) or not path or path.startswith("/")
                    or "\\" in path or "\x00" in path
                    or any(part in ("", ".", "..") for part in path.split("/"))
                    or path in seen):
                raise ValueError("unsafe or duplicate publication path")
            if any(part.lower() in {".git", ".ssh", ".aws", ".azure", ".kube",
                                    "__pycache__", ".env", "secrets", "credentials"}
                   or part.lower().startswith(".env.")
                   for part in path.split("/")):
                raise PermissionError("sensitive publication path is blocked")
            if content is not None and not isinstance(content, str):
                raise ValueError("publication content must be UTF-8 text or deletion")
            if mode not in ("100644", "100755"):
                raise ValueError("unsupported Git file mode")
            encoded = content.encode("utf-8") if content is not None else b""
            if len(encoded) > MAX_FILE_BYTES:
                raise ValueError("publication file exceeds size limit")
            total += len(encoded)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("publication change set exceeds byte limit")
            seen.add(path)
            normalized.append({"path": path, "content": content, "mode": mode})
        return sorted(normalized, key=lambda x: x["path"])

    @staticmethod
    def _branch(run_id: str) -> str:
        if not isinstance(run_id, str) or not RUN_RE.fullmatch(run_id):
            raise ValueError("invalid SoftwareRun identifier")
        slug = re.sub(r"[^a-zA-Z0-9-]+", "-", run_id).strip("-").lower()[:72]
        return "mindos/software-run/" + slug

    def publish_pull_request(self, *, tenant_id: str, repository_id: str,
                             run_id: str, base_commit: str, base_branch: str | None = None,
                             changes: list[dict], title: str,
                             body: str) -> dict:
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(base_commit)):
            raise ValueError("publication requires an immutable base commit SHA")
        if not isinstance(title, str) or not title.strip() or len(title) > 256:
            raise ValueError("pull request title is invalid")
        if not isinstance(body, str) or len(body) > 20000:
            raise ValueError("pull request body exceeds limit")
        repo = self.repository_resolver(tenant_id, repository_id)
        if not isinstance(repo, dict):
            raise PermissionError("repository is not registered for this tenant")
        full_name = repo.get("full_name")
        registered_default = repo.get("default_branch")
        base_branch = base_branch or registered_default
        if (not isinstance(full_name, str) or not REPO_RE.fullmatch(full_name)
                or not isinstance(registered_default, str)
                or not isinstance(base_branch, str)
                or not re.fullmatch(r"[A-Za-z0-9_./-]{1,128}", base_branch)
                or base_branch.startswith("-") or ".." in base_branch):
            raise ValueError("registered GitHub repository metadata is invalid")
        token = self.token_resolver(tenant_id, repository_id)
        owner, name = full_name.split("/", 1)
        prefix = "/repos/" + owner + "/" + name
        branch = self._branch(run_id)
        normalized = self._validate_changes(changes)

        # The approved base must still be the live target branch. If it
        # moved, stop for rebase and renewed review instead of opening a PR
        # against a different code base.
        target_ref = self._request(token=token, method="GET",
            path=prefix + "/git/ref/heads/" + base_branch)
        target_sha = (target_ref.get("object") or {}).get("sha") if isinstance(target_ref, dict) else None
        if target_sha != base_commit:
            raise PermissionError("target branch moved after baseline approval; rebase and re-review are required")

        # Resolve and pin the exact base tree. A moving branch is never used
        # as the parent of the generated commit.
        base = self._request(token=token, method="GET",
            path=prefix + "/git/commits/" + base_commit)
        if not isinstance(base, dict) or not isinstance(base.get("tree"), dict):
            raise RuntimeError("GitHub did not return the pinned base tree")
        base_tree = base["tree"].get("sha")
        if not isinstance(base_tree, str) or not re.fullmatch(r"[0-9a-f]{40,64}", base_tree):
            raise RuntimeError("GitHub base tree identity is invalid")

        tree_entries = []
        for item in normalized:
            if item["content"] is None:
                tree_entries.append({"path": item["path"], "mode": item["mode"],
                                     "type": "blob", "sha": None})
                continue
            blob = self._request(token=token, method="POST",
                path=prefix + "/git/blobs",
                payload={"content": item["content"], "encoding": "utf-8"})
            sha = blob.get("sha") if isinstance(blob, dict) else None
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
                raise RuntimeError("GitHub did not return a valid blob identity")
            tree_entries.append({"path": item["path"], "mode": item["mode"],
                                 "type": "blob", "sha": sha})

        tree = self._request(token=token, method="POST",
            path=prefix + "/git/trees",
            payload={"base_tree": base_tree, "tree": tree_entries})
        tree_sha = tree.get("sha") if isinstance(tree, dict) else None
        if not isinstance(tree_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", tree_sha):
            raise RuntimeError("GitHub did not return a valid tree identity")
        marker = "MindOS-SoftwareRun: " + run_id
        commit = self._request(token=token, method="POST",
            path=prefix + "/git/commits",
            payload={"message": marker + "\n\n" + title,
                     "tree": tree_sha, "parents": [base_commit]})
        commit_sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", commit_sha):
            raise RuntimeError("GitHub did not return a valid commit identity")

        # Branch creation is recoverable: if a previous attempt created the
        # deterministic branch, accept it only when its commit has our marker
        # and the exact approved base as its sole parent.
        ref_path = prefix + "/git/ref/heads/" + branch
        existing_ref = self._request(token=token, method="GET",
            path=ref_path, allow_404=True)
        if existing_ref:
            existing_sha = (existing_ref.get("object") or {}).get("sha")
            existing_commit = self._request(token=token, method="GET",
                path=prefix + "/git/commits/" + str(existing_sha))
            parents = existing_commit.get("parents", []) if isinstance(existing_commit, dict) else []
            if (existing_commit.get("message", "").splitlines()[0] != marker
                    or len(parents) != 1 or parents[0].get("sha") != base_commit):
                raise PermissionError("deterministic publication branch already exists with different content")
            commit_sha = existing_sha
        else:
            self._request(token=token, method="POST",
                path=prefix + "/git/refs",
                payload={"ref": "refs/heads/" + branch, "sha": commit_sha})

        # Recover if PR creation succeeded remotely but the caller lost the
        # response before persisting its database record.
        owner_login = owner
        pulls = self._request(token=token, method="GET",
            path=prefix + "/pulls?state=open&head=" + owner_login + ":" + branch
                 + "&base=" + base_branch)
        if not isinstance(pulls, list):
            raise RuntimeError("GitHub pull request lookup returned an invalid response")
        if pulls:
            pr = pulls[0]
        else:
            pr = self._request(token=token, method="POST",
                path=prefix + "/pulls",
                payload={"title": title, "head": branch, "base": base_branch,
                         "body": body, "draft": True})
        if not isinstance(pr, dict) or not isinstance(pr.get("number"), int) or not isinstance(pr.get("html_url"), str):
            raise RuntimeError("GitHub did not return a valid pull request")
        return {"provider": "github", "repository": full_name,
                "branch": branch, "base_branch": base_branch,
                "base_commit": base_commit, "commit_sha": commit_sha,
                "pull_request_number": pr["number"], "pull_request_url": pr["html_url"],
                "pull_request_state": pr.get("state", "open"),
                "draft": bool(pr.get("draft", True))}
