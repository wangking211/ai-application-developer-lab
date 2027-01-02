"""CH06 teaching adapter: bounded retries, typed faults and validated output.

Reuse LAB-004D ChatMessage and MockChatModel. The richer completion contract
is opt-in; existing Agent consumers and their ChatModel interface are unchanged.
"""
from dataclasses import dataclass
from decimal import Decimal
import json
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import math
import os
import time
from typing import Callable, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from lab_app.agent.llm import ChatMessage, MockChatModel


@dataclass(frozen=True)
class Capabilities:
    model: str
    json_validation: bool = True  # client-side, not provider-guaranteed schema
    streaming: bool = False
    tool_calling: bool = False


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Completion:
    text: str
    usage: Usage | None = None


class ProviderError(Exception):
    def __init__(self, code: str, *, retryable: bool = False,
                 retry_after: float | None = None):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.retry_after = retry_after


class Provider(Protocol):
    capabilities: Capabilities

    def complete(self, messages: list[ChatMessage], *,
                 timeout: float) -> Completion: ...


class MockAdapter:
    capabilities = Capabilities("offline-mock")

    def __init__(self):
        self.model = MockChatModel()

    def complete(self, messages: list[ChatMessage], *,
                 timeout: float) -> Completion:
        # Synthetic fixture counters; NOT actual tokenizer measurements.
        return Completion(self.model.complete(messages), Usage(100, 40))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the Authorization header to a redirect destination.
        return None


def _retry_after(value: str | None) -> float | None:
    try:
        seconds = float(value or "")
    except ValueError:
        if not value:
            return None
        try:
            at = parsedate_to_datetime(value)
            if at.tzinfo is None:
                return None
            seconds = max(0.0, at.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _usage(data: object) -> Usage | None:
    if not isinstance(data, dict):
        return None
    counts = (data.get("prompt_tokens"), data.get("completion_tokens"))
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    return Usage(*counts)


class OpenAICompatibleAdapter:
    """Minimal opt-in Chat Completions HTTP adapter; no automatic redirects.

    Administrator configures a trusted HTTPS endpoint via the environment;
    never accept an endpoint or credentials from an end-user request.
    urllib's timeout is a socket timeout, not a hard wall-clock cancellation.
    """
    MAX_BODY = 256 * 1024

    def __init__(self, *, base_url: str, api_key: str, model: str,
                 opener=None):
        try:
            parts = urlsplit(base_url)
            trusted_shape = (parts.scheme == "https" and parts.hostname
                             and not parts.username and not parts.password
                             and not parts.query and not parts.fragment)
        except ValueError:
            trusted_shape = False
        if not trusted_shape or not api_key.strip() or not model.strip():
            raise ValueError("trusted HTTPS AI_BASE_URL, AI_API_KEY and AI_MODEL required")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._key = api_key
        self.capabilities = Capabilities(model)
        self._opener = opener or build_opener(NoRedirect())

    def complete(self, messages: list[ChatMessage], *,
                 timeout: float) -> Completion:
        payload = {"model": self.capabilities.model,
                   "messages": [m.__dict__ for m in messages],
                   "temperature": 0.2}
        request = Request(self._url, data=json.dumps(payload).encode("utf-8"),
                          headers={"Authorization": "Bearer " + self._key,
                                   "Content-Type": "application/json"},
                          method="POST")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read(self.MAX_BODY + 1)
        except HTTPError as exc:
            code = exc.code
            retry_after = _retry_after(exc.headers.get("Retry-After")) if exc.headers else None
            exc.close()
            if code == 429:
                raise ProviderError("RATE_LIMIT", retryable=True,
                                    retry_after=retry_after) from None
            if 500 <= code <= 599:
                raise ProviderError("UPSTREAM_ERROR", retryable=True,
                                    retry_after=retry_after) from None
            if code in (401, 403):
                raise ProviderError("AUTH_ERROR") from None
            raise ProviderError("HTTP_ERROR") from None
        except TimeoutError:
            raise ProviderError("TIMEOUT", retryable=True) from None
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise ProviderError("TIMEOUT", retryable=True) from None
            # Fail closed on TLS/certificate/configuration errors. Do not
            # automatically retry arbitrary network or security failures.
            raise ProviderError("NETWORK_ERROR") from None
        except (OSError, HTTPException):
            raise ProviderError("NETWORK_ERROR") from None
        if len(body) > self.MAX_BODY:
            raise ProviderError("RESPONSE_TOO_LARGE")
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise TypeError
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError, RecursionError):
            raise ProviderError("INVALID_PROVIDER_RESPONSE") from None
        return Completion(content, _usage(data.get("usage")))


def build_provider(mode: str = "mock") -> Provider:
    if mode == "mock":
        return MockAdapter()
    if mode == "openai-compatible":
        return OpenAICompatibleAdapter(
            base_url=os.environ.get("AI_BASE_URL", ""),
            api_key=os.environ.get("AI_API_KEY", ""),
            model=os.environ.get("AI_MODEL", ""),
        )
    raise ValueError("unsupported provider mode")


SYSTEM = (
    'Return only a JSON object with keys response (string), evidence (array '
    'of strings), limitations (array of strings). Use synthetic course data '
    'only; do not claim evidence that has not been supplied.'
)


@dataclass(frozen=True)
class StructuredAnswer:
    response: str
    evidence: tuple[str, ...]
    limitations: tuple[str, ...]


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_answer(text: str) -> StructuredAnswer:
    if not isinstance(text, str) or len(text) > 16_000:
        raise ProviderError("INVALID_OUTPUT")
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ProviderError("INVALID_OUTPUT") from None
    if not isinstance(data, dict) or set(data) != {"response", "evidence", "limitations"}:
        raise ProviderError("INVALID_OUTPUT")
    if not isinstance(data["response"], str) or not 1 <= len(data["response"].strip()) <= 4_000:
        raise ProviderError("INVALID_OUTPUT")
    for key in ("evidence", "limitations"):
        value = data[key]
        if (not isinstance(value, list) or len(value) > 20
                or any(not isinstance(item, str) or len(item) > 1_000 for item in value)):
            raise ProviderError("INVALID_OUTPUT")
    return StructuredAnswer(data["response"], tuple(data["evidence"]), tuple(data["limitations"]))


@dataclass(frozen=True)
class Policy:
    max_attempts: int = 3
    attempt_timeout: float = 4.0
    total_budget: float = 10.0
    initial_delay: float = 0.5
    max_delay: float = 3.0
    failure_threshold: int = 3
    cooldown: float = 15.0

    def __post_init__(self):
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 5:
            raise ValueError("max_attempts must be 1..5")
        if type(self.failure_threshold) is not int or not 1 <= self.failure_threshold <= 20:
            raise ValueError("failure_threshold must be 1..20")
        values = (self.attempt_timeout, self.total_budget, self.initial_delay,
                  self.max_delay, self.cooldown)
        if any(not math.isfinite(v) or v <= 0 for v in values):
            raise ValueError("timeouts and delays must be finite and positive")
        if self.initial_delay > self.max_delay:
            raise ValueError("initial_delay exceeds max_delay")


@dataclass(frozen=True)
class Result:
    answer: StructuredAnswer
    attempts: int
    elapsed_seconds: float
    usage: Usage | None


class ResilientClient:
    """Single-threaded exercise circuit breaker, one instance per provider.

    A trip counts exhausted transient logical calls, not attempts. After the
    cooldown one synchronous probe is allowed. Not a distributed rate limiter.
    """
    def __init__(self, provider: Provider, policy: Policy = Policy(), *,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.provider = provider
        self.policy = policy
        self.clock = clock
        self.sleep = sleep
        self.failures = 0
        self.open_until: float | None = None

    def ask(self, question: str) -> Result:
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
            raise ValueError("question must contain 1..500 characters")
        started = self.clock()
        if self.open_until is not None and started < self.open_until:
            raise ProviderError("CIRCUIT_OPEN")
        deadline = started + self.policy.total_budget
        messages = [ChatMessage("system", SYSTEM), ChatMessage("user", question.strip())]
        attempt_limit = 1 if self.open_until is not None else self.policy.max_attempts
        for attempt in range(1, attempt_limit + 1):
            remaining = deadline - self.clock()
            if remaining <= 0:
                self._record_failure()
                raise ProviderError("BUDGET_EXHAUSTED")
            try:
                completion = self.provider.complete(
                    messages, timeout=min(self.policy.attempt_timeout, remaining))
            except ProviderError as exc:
                if not exc.retryable:
                    # A permanent error is not a transient outage; keep a
                    # half-open breaker closed and require operator correction.
                    self.failures = 0
                    self.open_until = None
                    raise
                if attempt == attempt_limit:
                    self._record_failure()
                    raise
                delay = min(self.policy.max_delay,
                            self.policy.initial_delay * 2 ** (attempt - 1))
                if exc.retry_after is not None:
                    retry_after = exc.retry_after
                    if not math.isfinite(retry_after) or retry_after < 0:
                        self._record_failure()
                        raise ProviderError("INVALID_RETRY_AFTER") from None
                    delay = max(delay, retry_after)
                if delay >= deadline - self.clock():
                    self._record_failure()
                    raise ProviderError("BUDGET_EXHAUSTED") from None
                self.sleep(delay)
                continue
            if self.clock() >= deadline:
                self._record_failure()
                raise ProviderError("BUDGET_EXHAUSTED")
            # Successful transport closes breaker; schema failures do not retry.
            self.failures = 0
            self.open_until = None
            answer = parse_answer(completion.text)
            return Result(answer, attempt, self.clock() - started, completion.usage)
        raise AssertionError("unreachable")

    def _record_failure(self):
        self.failures += 1
        if self.failures >= self.policy.failure_threshold or self.open_until is not None:
            self.open_until = self.clock() + self.policy.cooldown


def estimate_cost(usage: Usage | None, *, input_per_million: Decimal,
                  output_per_million: Decimal) -> Decimal | None:
    """Estimate only successful completion usage, at explicitly supplied rates."""
    for rate in (input_per_million, output_per_million):
        if not isinstance(rate, Decimal) or not rate.is_finite() or rate < 0:
            raise ValueError("rates must be finite non-negative Decimal values")
    if usage is None:
        return None
    if any(type(n) is not int or n < 0 for n in (usage.input_tokens, usage.output_tokens)):
        raise ValueError("invalid token usage")
    return (usage.input_tokens * input_per_million +
            usage.output_tokens * output_per_million) / Decimal(1_000_000)
