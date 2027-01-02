"""Validate a CH01 business-scenario canvas using only the Python standard library.

The validator checks completeness, not business correctness or production readiness.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path
from typing import Any

REQUIRED_TEXT = ("scenario_name", "business_context")
REQUIRED_LISTS = (
    "user_roles", "current_process", "proposed_process", "inputs", "outputs",
    "non_goals", "human_handoff_conditions",
)
FIT_FIELDS = (
    "digitizable_input", "high_frequency", "verifiable_output",
    "controlled_failure_consequence", "lawful_data_source",
)


def validate_scenario(data: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["root must be a JSON object"]
    for field in REQUIRED_TEXT:
        value = data.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field} must be a non-empty string")
    for field in REQUIRED_LISTS:
        value = data.get(field)
        if not isinstance(value, list) or not value:
            errors.append(f"{field} must be a non-empty list")
        elif any(not isinstance(item, str) or not item.strip() for item in value):
            errors.append(f"{field} items must be non-empty strings")

    metrics = data.get("success_metrics")
    if not isinstance(metrics, list) or len(metrics) < 3:
        errors.append("success_metrics must contain at least 3 metrics")
    else:
        for index, metric in enumerate(metrics):
            prefix = f"success_metrics[{index}]"
            if not isinstance(metric, dict):
                errors.append(f"{prefix} must be an object")
                continue
            for field in ("name", "unit", "measurement_method"):
                if not isinstance(metric.get(field), str) or not metric[field].strip():
                    errors.append(f"{prefix}.{field} must be a non-empty string")
            for field in ("baseline", "target"):
                value = metric.get(field)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    errors.append(f"{prefix}.{field} must be numeric")
            baseline, target = metric.get("baseline"), metric.get("target")
            if (isinstance(baseline, (int, float)) and not isinstance(baseline, bool)
                    and isinstance(target, (int, float)) and not isinstance(target, bool)
                    and baseline == target):
                errors.append(f"{prefix} baseline and target must differ")

    risks = data.get("risks")
    if not isinstance(risks, list) or len(risks) < 3:
        errors.append("risks must contain at least 3 risk controls")
    else:
        for index, risk in enumerate(risks):
            prefix = f"risks[{index}]"
            if not isinstance(risk, dict):
                errors.append(f"{prefix} must be an object")
                continue
            for field in ("risk", "impact", "control", "owner"):
                if not isinstance(risk.get(field), str) or not risk[field].strip():
                    errors.append(f"{prefix}.{field} must be a non-empty string")

    fit = data.get("ai_fit")
    if not isinstance(fit, dict):
        errors.append("ai_fit must be an object")
    else:
        for field in FIT_FIELDS:
            if type(fit.get(field)) is not bool:
                errors.append(f"ai_fit.{field} must be a boolean")
    return errors


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("Usage: python validate_scenario.py <scenario.json>")
        return 2
    path = Path(args[0])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"ERROR: cannot read input file: {exc}")
        return 2
    except json.JSONDecodeError as exc:
        print(f"ERROR: invalid JSON at line {exc.lineno}, column {exc.colno}")
        return 2
    errors = validate_scenario(data)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("VALID: scenario canvas structure is complete")
    print("NOTE: this is a structural check, not a business or safety approval")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
