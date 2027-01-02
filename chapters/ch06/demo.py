"""Run offline by default. The explicit real mode can incur model charges."""
import argparse
from decimal import Decimal
import json

from .provider import ResilientClient, ProviderError, build_provider, estimate_cost


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=["mock", "openai-compatible"], default="mock")
    args = parser.parse_args()
    try:
        provider = build_provider(args.provider)
        result = ResilientClient(provider).ask("请介绍合成的 AI101 课程")
    except (ProviderError, ValueError) as exc:
        print("调用失败:", exc)
        return 1
    print(json.dumps({"model": provider.capabilities.model,
                      "response": result.answer.response,
                      "evidence": result.answer.evidence,
                      "limitations": result.answer.limitations,
                      "attempts": result.attempts,
                      "elapsed_seconds": round(result.elapsed_seconds, 3),
                      "usage": result.usage.__dict__ if result.usage else None},
                     ensure_ascii=False, indent=2))
    if args.provider == "mock":
        cost = estimate_cost(result.usage, input_per_million=Decimal("1"),
                             output_per_million=Decimal("2"))
        print("模拟计价（非真实价格）:", cost)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
