"""Student scaffold: implement each TODO, compare with ../provider.py."""
from decimal import Decimal
from chapters.ch06.provider import Provider, Policy, Usage


def next_delay(policy: Policy, attempt: int, retry_after: float | None,
               remaining: float) -> float:
    """TODO: bounded exponential delay; honor Retry-After and reject exhausted budget."""
    raise NotImplementedError


def estimate_success_cost(usage: Usage | None, input_rate: Decimal,
                          output_rate: Decimal) -> Decimal | None:
    """TODO: compute cost at explicit per-million rates; preserve unknown usage."""
    raise NotImplementedError


def exercise(provider: Provider, question: str, policy: Policy):
    """TODO: construct ChatMessage, apply fault policy, validate JSON, return result.

    Start with MockAdapter; add injected fault tests before trying a real endpoint.
    """
    raise NotImplementedError
