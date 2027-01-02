"""Context-window and cost planning with explicit heuristic assumptions.

Character-based token estimates are rough only. Use the target model tokenizer
or provider usage metadata for production decisions.
"""
import json
import sys
from pathlib import Path


def estimate_tokens(text, chars_per_token=2.0):
    if chars_per_token <= 0:
        raise ValueError("chars_per_token must be positive")
    return 0 if not text else int(len(text) / chars_per_token + 0.999999)


def plan_budget(scenario):
    required = ("context_window", "system_chars", "history_chars", "retrieval_chars",
                "max_output_tokens", "safety_margin_tokens", "chars_per_token")
    missing = [key for key in required if key not in scenario]
    if missing:
        raise ValueError("missing fields: " + ", ".join(missing))
    for key in required:
        value = scenario[key]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{key} must be numeric")
    if scenario["context_window"] <= 0 or scenario["chars_per_token"] <= 0:
        raise ValueError("context_window and chars_per_token must be positive")
    for key in ("system_chars", "history_chars", "retrieval_chars",
                "max_output_tokens", "safety_margin_tokens"):
        if scenario[key] < 0:
            raise ValueError(f"{key} must be non-negative")
    parts = {name: estimate_tokens("x" * int(scenario[f"{name}_chars"]), scenario["chars_per_token"])
             for name in ("system", "history", "retrieval")}
    input_tokens = sum(parts.values())
    reserved = input_tokens + scenario["max_output_tokens"] + scenario["safety_margin_tokens"]
    overflow = max(0, reserved - scenario["context_window"])
    return {
        "system_tokens_estimate": parts["system"],
        "history_tokens_estimate": parts["history"],
        "retrieval_tokens_estimate": parts["retrieval"],
        "estimated_input_tokens": input_tokens,
        "reserved_output_tokens": scenario["max_output_tokens"],
        "safety_margin_tokens": scenario["safety_margin_tokens"],
        "context_window": scenario["context_window"],
        "reserved_total": reserved,
        "overflow_tokens": overflow,
        "fits": overflow == 0,
        "recommendation": "Within estimated budget." if overflow == 0 else
            f"Reduce input/context by at least {overflow} estimated tokens or choose a larger context window."
    }


def estimate_cost(input_tokens, output_tokens, input_price_per_million,
                  output_price_per_million, daily_calls=1, days=30):
    values = (input_tokens, output_tokens, input_price_per_million,
              output_price_per_million, daily_calls, days)
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0 for v in values):
        raise ValueError("cost inputs must be non-negative numbers")
    per_call = (input_tokens * input_price_per_million
                + output_tokens * output_price_per_million) / 1_000_000
    daily = per_call * daily_calls
    return {"per_call": per_call, "daily": daily, "period": daily * days}


def main(argv=None):
    args = argv if argv is not None else sys.argv[1:]
    path = Path(args[0]) if args else Path(__file__).with_name("pricing_scenarios.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Cannot load scenario file: {exc}")
        return 2
    for scenario in data.get("scenarios", []):
        print(f"\n[{scenario.get('name', 'unnamed')}]")
        for key, value in plan_budget(scenario).items():
            print(f"{key}: {value}")
    for model in data.get("models", []):
        cost = estimate_cost(model["input_tokens"], model["output_tokens"],
                             model["input_price_per_million"], model["output_price_per_million"],
                             model.get("daily_calls", 1), model.get("days", 30))
        print(f"\n[{model['name']}] cost estimate: {cost}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
