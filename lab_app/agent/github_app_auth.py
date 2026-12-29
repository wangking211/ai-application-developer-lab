"""GitHub App installation-token provider.

App private keys are supplied by trusted server bootstrap/secret manager and
never persisted by this module. Installation tokens are cached only in memory.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import threading
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class GitHubAppTokenError(RuntimeError):
    """Raised when an App JWT or installation token cannot be obtained."""


class GitHubAppInstallationTokenProvider:
    API_ROOT = "https://api.github.com"

    def __init__(self, *, app_id: str, installation_id: str,
                 private_key_provider, transport=None,
                 api_root: str = API_ROOT, timeout_seconds: int = 15):
        if (not isinstance(app_id, (str, int)) or not re.fullmatch(r"[0-9]+", str(app_id))
                or not isinstance(installation_id, (str, int))
                or not re.fullmatch(r"[0-9]+", str(installation_id))):
            raise ValueError("GitHub App ID and installation ID must be numeric identifiers")
        if not callable(private_key_provider):
            raise ValueError("private_key_provider must be callable")
        if not 1 <= timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be between 1 and 60")
        self.app_id = str(app_id)
        self.installation_id = str(installation_id)
        self._private_key_provider = private_key_provider
        self._transport = transport or self._urlopen_transport
        self.api_root = api_root.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._cached_token = None
        self._expires_at = None
        self._lock = threading.RLock()

    @staticmethod
    def _urlopen_transport(url, *, headers, body, timeout):
        request = Request(url, data=body, headers=headers, method="POST")
        try:
            with urlopen(request, timeout=timeout) as response:
                return response.status, response.read(256 * 1024)
        except HTTPError as exc:
            return exc.code, exc.read(64 * 1024)
        except (URLError, TimeoutError) as exc:
            raise GitHubAppTokenError("GitHub App token transport unavailable") from exc

    def _create_app_jwt(self) -> str:
        try:
            import jwt
        except ImportError as exc:
            raise GitHubAppTokenError(
                "Install requirements-github.txt to enable GitHub App authentication") from exc
        now = datetime.now(timezone.utc)
        claims = {
            "iat": int((now - timedelta(seconds=60)).timestamp()),
            "exp": int((now + timedelta(minutes=8)).timestamp()),
            "iss": self.app_id,
        }
        private_key = self._private_key_provider()
        if not isinstance(private_key, str) or "PRIVATE KEY" not in private_key:
            raise GitHubAppTokenError("GitHub App private key is unavailable")
        try:
            return jwt.encode(claims, private_key, algorithm="RS256")
        except Exception as exc:
            raise GitHubAppTokenError("Unable to sign GitHub App JWT") from exc

    def _exchange_installation_token(self) -> tuple[str, datetime]:
        app_jwt = self._create_app_jwt()
        url = f"{self.api_root}/app/installations/{self.installation_id}/access_tokens"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {app_jwt}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "AI-Application-Developer-Lab",
            "Content-Type": "application/json",
        }
        status, raw = self._transport(
            url, headers=headers, body=json.dumps({}).encode("utf-8"),
            timeout=self.timeout_seconds)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GitHubAppTokenError("GitHub App token endpoint returned invalid JSON") from exc
        if status < 200 or status >= 300:
            message = data.get("message", "unknown error") if isinstance(data, dict) else "unknown error"
            raise GitHubAppTokenError(
                f"GitHub App installation token request failed ({status}): {str(message)[:300]}")
        token = data.get("token") if isinstance(data, dict) else None
        expires = data.get("expires_at") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token.strip() or not isinstance(expires, str):
            raise GitHubAppTokenError("GitHub App token response omitted token or expiry")
        try:
            expires_at = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        except ValueError as exc:
            raise GitHubAppTokenError("GitHub App token expiry is invalid") from exc
        if expires_at.tzinfo is None:
            raise GitHubAppTokenError("GitHub App token expiry must include timezone")
        return token, expires_at.astimezone(timezone.utc)

    def __call__(self) -> str:
        with self._lock:
            now = datetime.now(timezone.utc)
            if (self._cached_token and self._expires_at
                    and now + timedelta(minutes=2) < self._expires_at):
                return self._cached_token
            token, expires_at = self._exchange_installation_token()
            if expires_at <= now + timedelta(seconds=30):
                raise GitHubAppTokenError("GitHub App returned an almost-expired token")
            self._cached_token = token
            self._expires_at = expires_at
            return token
