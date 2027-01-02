import io
import json
import os
import unittest
from decimal import Decimal
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from chapters.ch06.provider import (
    Capabilities, Completion, MockAdapter, NoRedirect, OpenAICompatibleAdapter,
    Policy, ProviderError, ResilientClient, Usage, build_provider, estimate_cost,
    parse_answer,
)
from lab_app.agent.llm import ChatMessage

VALID = Completion(json.dumps({"response": "answer", "evidence": [],
                               "limitations": ["synthetic"]}), Usage(20, 10))


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Scripted:
    capabilities = Capabilities("scripted-test")

    def __init__(self, events):
        self.events = list(events)
        self.timeouts = []

    def complete(self, messages, *, timeout):
        self.timeouts.append(timeout)
        event = self.events.pop(0)
        if isinstance(event, Exception):
            raise event
        if callable(event):
            return event()
        return event


class FakeOpener:
    def __init__(self, event):
        self.event = event
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append((request, timeout))
        if isinstance(self.event, Exception):
            raise self.event
        return io.BytesIO(self.event)


class ResilienceTests(unittest.TestCase):
    def client(self, events, **policy):
        clock = Clock()
        scripted = Scripted(events)
        return ResilientClient(scripted, Policy(**policy),
                               clock=clock, sleep=clock.sleep), scripted, clock

    def assert_code(self, code, fn):
        with self.assertRaises(ProviderError) as error:
            fn()
        self.assertEqual(error.exception.code, code)

    def test_mock_is_deterministic_and_offline(self):
        client = ResilientClient(MockAdapter())
        a = client.ask("课程")
        b = client.ask("课程")
        self.assertEqual(a.answer, b.answer)
        self.assertEqual(a.attempts, 1)
        self.assertEqual(a.usage, Usage(100, 40))

    def test_default_provider_ignores_real_credentials(self):
        with patch.dict(os.environ, {"AI_API_KEY": "fake"}, clear=True):
            self.assertIsInstance(build_provider(), MockAdapter)
            with self.assertRaises(ValueError):
                build_provider("openai-compatible")

    def test_valid_structured_output_and_usage(self):
        client, provider, clock = self.client([VALID])
        result = client.ask("test")
        self.assertEqual(result.answer.response, "answer")
        self.assertEqual(result.usage, Usage(20, 10))
        self.assertEqual(provider.timeouts, [4.0])

    def test_input_validation_does_not_call_provider(self):
        client, provider, clock = self.client([VALID])
        for question in ("", "   ", "x" * 501, None):
            with self.subTest(question=question):
                with self.assertRaises(ValueError):
                    client.ask(question)
        self.assertEqual(provider.timeouts, [])

    def test_input_boundary_500(self):
        client, _, _ = self.client([VALID])
        self.assertEqual(client.ask("x" * 500).attempts, 1)

    def test_429_honors_retry_after(self):
        client, provider, clock = self.client([
            ProviderError("RATE_LIMIT", retryable=True, retry_after=2), VALID])
        self.assertEqual(client.ask("test").attempts, 2)
        self.assertEqual(clock.sleeps, [2])

    def test_5xx_timeout_exponential_backoff(self):
        client, provider, clock = self.client([
            ProviderError("UPSTREAM_ERROR", retryable=True),
            ProviderError("TIMEOUT", retryable=True), VALID])
        self.assertEqual(client.ask("test").attempts, 3)
        self.assertEqual(clock.sleeps, [0.5, 1.0])

    def test_budget_blocks_wait_beyond_deadline(self):
        client, provider, clock = self.client(
            [ProviderError("RATE_LIMIT", retryable=True, retry_after=20), VALID])
        self.assert_code("BUDGET_EXHAUSTED", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 1)
        self.assertEqual(clock.sleeps, [])

    def test_per_attempt_timeout_is_clipped_to_budget(self):
        client, provider, clock = self.client([
            ProviderError("TIMEOUT", retryable=True), VALID],
            total_budget=2, attempt_timeout=4)
        self.assertEqual(client.ask("test").attempts, 2)
        self.assertEqual(provider.timeouts, [2, 1.5])

    def test_response_after_budget_is_rejected(self):
        clock = Clock()
        def late():
            clock.now = 10
            return VALID
        client = ResilientClient(Scripted([late]), clock=clock, sleep=clock.sleep)
        self.assert_code("BUDGET_EXHAUSTED", lambda: client.ask("test"))

    def test_no_retry_on_auth(self):
        client, provider, clock = self.client([ProviderError("AUTH_ERROR"), VALID])
        self.assert_code("AUTH_ERROR", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 1)
        self.assertEqual(clock.sleeps, [])

    def test_attempt_limit(self):
        client, provider, _ = self.client(
            [ProviderError("TIMEOUT", retryable=True)] * 4)
        self.assert_code("TIMEOUT", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 3)

    def test_circuit_open_and_recovery(self):
        client, provider, clock = self.client([
            ProviderError("TIMEOUT", retryable=True),
            ProviderError("TIMEOUT", retryable=True), VALID],
            max_attempts=1, failure_threshold=2, cooldown=5)
        for _ in range(2):
            self.assert_code("TIMEOUT", lambda: client.ask("test"))
        self.assert_code("CIRCUIT_OPEN", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 2)
        clock.sleep(5)
        self.assertEqual(client.ask("test").attempts, 1)
        self.assertIsNone(client.open_until)

    def test_failed_recovery_probe_reopens(self):
        client, provider, clock = self.client(
            [ProviderError("TIMEOUT", retryable=True)] * 3,
            max_attempts=2, failure_threshold=1, cooldown=5)
        self.assert_code("TIMEOUT", lambda: client.ask("test"))
        clock.sleep(5)
        self.assert_code("TIMEOUT", lambda: client.ask("test"))
        self.assert_code("CIRCUIT_OPEN", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 3)

    def test_schema_failures_do_not_retry(self):
        client, provider, clock = self.client([Completion("not-json"), VALID])
        self.assert_code("INVALID_OUTPUT", lambda: client.ask("test"))
        self.assertEqual(len(provider.timeouts), 1)

    def test_schema_rejects_missing_extra_duplicate_wrong_type(self):
        for invalid in [
            '{}', '[]', 'null', 'not JSON',
            '{"response":"ok","evidence":[],"limitations":[],"extra":true}',
            '{"response":"a","response":"b","evidence":[],"limitations":[]}',
            '{"response":true,"evidence":[],"limitations":[]}',
            '{"response":" ","evidence":[],"limitations":[]}',
            '{"response":"ok","evidence":[42],"limitations":[]}',
            "x" * 16001,
        ]:
            with self.subTest(invalid=invalid[:100]):
                self.assert_code("INVALID_OUTPUT", lambda: parse_answer(invalid))

    def test_policy_rejects_invalid_values(self):
        for kw in ({"max_attempts": 0}, {"max_attempts": 6},
                   {"attempt_timeout": float("inf")}, {"total_budget": 0},
                   {"initial_delay": 5, "max_delay": 1}, {"failure_threshold": 0}):
            with self.subTest(kw=kw):
                with self.assertRaises(ValueError):
                    Policy(**kw)

    def test_cost_arithmetic_and_unknown_usage(self):
        rates = dict(input_per_million=Decimal("1"), output_per_million=Decimal("2"))
        self.assertEqual(estimate_cost(Usage(100, 40), **rates), Decimal("0.00018"))
        self.assertIsNone(estimate_cost(None, **rates))
        with self.assertRaises(ValueError):
            estimate_cost(Usage(1, 1), input_per_million=Decimal("-1"),
                          output_per_million=Decimal("2"))


class RealAdapterContractTests(unittest.TestCase):
    def invoke(self, event):
        opener = FakeOpener(event)
        provider = OpenAICompatibleAdapter(base_url="https://model.example.invalid/v1",
                                           api_key="fake-test-key", model="fixture",
                                           opener=opener)
        return provider.complete([ChatMessage("user", "synthetic")], timeout=1), opener

    def test_compatible_json_and_usage(self):
        body = json.dumps({"choices": [{"message": {"content": VALID.text}}],
                           "usage": {"prompt_tokens": 20, "completion_tokens": 10}}).encode()
        completion, opener = self.invoke(body)
        self.assertEqual(completion, VALID)
        req, timeout = opener.requests[0]
        self.assertEqual(timeout, 1)
        self.assertEqual(req.full_url, "https://model.example.invalid/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer fake-test-key")
        self.assertEqual(json.loads(req.data)["model"], "fixture")

    def test_missing_usage_is_not_zero(self):
        completion, _ = self.invoke(json.dumps({"choices": [
            {"message": {"content": VALID.text}}]}).encode())
        self.assertIsNone(completion.usage)

    def test_http_error_classification_and_redaction(self):
        for status, expected, retryable in [
            (429, "RATE_LIMIT", True), (503, "UPSTREAM_ERROR", True),
            (401, "AUTH_ERROR", False), (403, "AUTH_ERROR", False),
            (400, "HTTP_ERROR", False), (302, "HTTP_ERROR", False),
        ]:
            with self.subTest(status=status):
                error = HTTPError("https://model.example.invalid", status,
                                  "sensitive sentinel", {"Retry-After": "2"},
                                  io.BytesIO(b"secret"))
                with self.assertRaises(ProviderError) as raised:
                    self.invoke(error)
                self.assertEqual(raised.exception.code, expected)
                self.assertEqual(raised.exception.retryable, retryable)
                self.assertNotIn("sensitive", str(raised.exception))
                if retryable:
                    self.assertEqual(raised.exception.retry_after, 2)

    def test_retry_after_http_date(self):
        error = HTTPError("https://model.example.invalid", 429, "busy",
                          {"Retry-After": "Thu, 01 Jan 1970 00:00:10 GMT"},
                          io.BytesIO(b""))
        with patch("chapters.ch06.provider.time.time", return_value=8):
            with self.assertRaises(ProviderError) as raised:
                self.invoke(error)
        self.assertEqual(raised.exception.retry_after, 2)

    def test_timeout_and_network_errors(self):
        for error, expected in [(TimeoutError("secret"), "TIMEOUT"),
                                (URLError(TimeoutError()), "TIMEOUT"),
                                (URLError("secret"), "NETWORK_ERROR")]:
            with self.subTest(error=error):
                with self.assertRaises(ProviderError) as raised:
                    self.invoke(error)
                self.assertEqual(raised.exception.code, expected)
                self.assertNotIn("secret", str(raised.exception))

    def test_malformed_and_oversized_provider_response(self):
        for body, code in [(b"bad", "INVALID_PROVIDER_RESPONSE"),
                           (b'{"choices":[]}', "INVALID_PROVIDER_RESPONSE"),
                           (b"x" * (OpenAICompatibleAdapter.MAX_BODY + 1), "RESPONSE_TOO_LARGE")]:
            with self.subTest(code=code):
                with self.assertRaises(ProviderError) as raised:
                    self.invoke(body)
                self.assertEqual(raised.exception.code, code)

    def test_https_and_no_redirect(self):
        for url in ("http://example.invalid", "https://user:pass@example.invalid",
                    "https://example.invalid/?secret=x"):
            with self.assertRaises(ValueError):
                OpenAICompatibleAdapter(base_url=url, api_key="fake", model="model")
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, "", {},
                                                        "https://other.invalid"))


if __name__ == "__main__":
    unittest.main()
