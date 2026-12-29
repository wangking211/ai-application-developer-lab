import json
import unittest
from datetime import datetime, timedelta, timezone

try:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization
    JWT_AVAILABLE = True
except ImportError:
    jwt = None
    rsa = None
    serialization = None
    JWT_AVAILABLE = False

from lab_app.agent.github_app_auth import (
    GitHubAppInstallationTokenProvider, GitHubAppTokenError,
)


class FakeTokenTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, *, headers, body, timeout):
        self.calls.append({"url": url, "headers": headers,
                           "body": json.loads(body), "timeout": timeout})
        status, payload = self.responses.pop(0)
        return status, json.dumps(payload).encode()


@unittest.skipUnless(JWT_AVAILABLE, "PyJWT/cryptography optional dependencies are absent")
class GitHubAppTokenProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.private_key = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()).decode()

    def response(self, token="ghs-test-installation-token", minutes=50):
        expiry = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        return 201, {"token": token, "expires_at": expiry}

    def test_creates_app_jwt_and_exchanges_for_installation_token(self):
        transport = FakeTokenTransport([self.response()])
        provider = GitHubAppInstallationTokenProvider(
            app_id="12345", installation_id="67890",
            private_key_provider=lambda: self.private_key, transport=transport)
        token = provider()
        self.assertEqual(token, "ghs-test-installation-token")
        call = transport.calls[0]
        self.assertTrue(call["url"].endswith("/app/installations/67890/access_tokens"))
        app_jwt = call["headers"]["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(app_jwt, options={"verify_signature": False})
        self.assertEqual(claims["iss"], "12345")
        self.assertLessEqual(claims["exp"] - claims["iat"], 9 * 60)

    def test_caches_token_in_memory_until_refresh_window(self):
        transport = FakeTokenTransport([self.response()])
        provider = GitHubAppInstallationTokenProvider(
            app_id="12345", installation_id="67890",
            private_key_provider=lambda: self.private_key, transport=transport)
        self.assertEqual(provider(), provider())
        self.assertEqual(len(transport.calls), 1)

    def test_never_logs_or_exposes_token_in_errors(self):
        transport = FakeTokenTransport([(403, {"message": "installation not authorized"})])
        provider = GitHubAppInstallationTokenProvider(
            app_id="12345", installation_id="67890",
            private_key_provider=lambda: self.private_key, transport=transport)
        with self.assertRaises(GitHubAppTokenError) as error:
            provider()
        self.assertNotIn("private", str(error.exception))
        self.assertNotIn("ghs-test-installation-token", str(error.exception))

    def test_missing_private_key_fails_closed(self):
        provider = GitHubAppInstallationTokenProvider(
            app_id="12345", installation_id="67890",
            private_key_provider=lambda: "", transport=FakeTokenTransport([]))
        with self.assertRaises(GitHubAppTokenError):
            provider()

    def test_rejects_token_with_invalid_expiry(self):
        transport = FakeTokenTransport([(201, {
            "token": "ghs-invalid-expiry", "expires_at": "not-a-date"})])
        provider = GitHubAppInstallationTokenProvider(
            app_id="12345", installation_id="67890",
            private_key_provider=lambda: self.private_key, transport=transport)
        with self.assertRaises(GitHubAppTokenError):
            provider()


if __name__ == "__main__":
    unittest.main()
