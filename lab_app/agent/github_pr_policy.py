"""Fail-closed merge readiness evaluation.

This module only evaluates whether a PR may be presented for human approval.
It never merges a pull request or bypasses GitHub branch protection.
"""
from __future__ import annotations


def _latest_review_states(reviews: list[dict]) -> dict[str, str]:
    latest = {}
    for review in reviews:
        user = review.get("user") or {}
        login = user.get("login") if isinstance(user, dict) else review.get("author")
        state = str(review.get("state", "")).upper()
        submitted = review.get("submitted_at") or review.get("created_at") or ""
        if login and state in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}:
            if login not in latest or submitted >= latest[login][0]:
                latest[login] = (submitted, state)
    return {login: value[1] for login, value in latest.items()}


def evaluate_pr_readiness(*, snapshot: dict, branch_protection: dict | None,
                          reviews: list[dict], required_statuses: list[str] | None = None) -> dict:
    """Return a machine-readable gate result; unknown inputs always block."""
    reasons = []
    if not isinstance(snapshot, dict):
        return {"ready_for_human_approval": False, "state": "blocked",
                "reasons": ["PR snapshot is unavailable"]}
    if not isinstance(branch_protection, dict):
        reasons.append("Branch protection could not be verified")
        protection = {}
    else:
        protection = branch_protection

    if snapshot.get("state") != "open" or snapshot.get("merged"):
        reasons.append("Pull request is not open")
    if snapshot.get("draft"):
        reasons.append("Pull request is still a draft")
    if snapshot.get("head_matches_reviewed_manifest") is not True:
        reasons.append("PR head SHA does not match the reviewed change manifest")
    if snapshot.get("unresolved_threads") != 0:
        reasons.append("Unresolved review threads remain")

    review_protection = protection.get("required_pull_request_reviews")
    if not isinstance(review_protection, dict):
        reasons.append("Required review policy is unavailable")
        required_approvals = None
    else:
        required_approvals = review_protection.get("required_approving_review_count")
        if not isinstance(required_approvals, int) or required_approvals < 0:
            reasons.append("Required approval count is unavailable")
            required_approvals = None

    latest = _latest_review_states(reviews if isinstance(reviews, list) else [])
    approval_count = sum(1 for state in latest.values() if state == "APPROVED")
    if required_approvals is not None and approval_count < required_approvals:
        reasons.append(
            f"Insufficient approvals ({approval_count}/{required_approvals})")
    if any(state == "CHANGES_REQUESTED" for state in latest.values()):
        reasons.append("A reviewer has requested changes")

    status_policy = protection.get("required_status_checks")
    if not isinstance(status_policy, dict):
        reasons.append("Required status-check policy is unavailable")
    else:
        contexts = status_policy.get("contexts") or []
        checks = status_policy.get("checks") or []
        configured = set(required_statuses or [])
        configured.update(x for x in contexts if isinstance(x, str))
        configured.update(
            x.get("context") for x in checks
            if isinstance(x, dict) and isinstance(x.get("context"), str))
        observed = {}
        for item in snapshot.get("checks") or []:
            name = item.get("context") or item.get("name")
            state = str(item.get("state") or item.get("status") or "").lower()
            if name:
                observed[name] = state
        for item in snapshot.get("workflow_runs") or []:
            name = item.get("name")
            state = str(item.get("conclusion") or item.get("status") or "").lower()
            if name:
                observed[name] = state
        if not configured:
            reasons.append("No required status checks could be verified")
        for name in sorted(configured):
            if observed.get(name) not in {"success", "successful"}:
                reasons.append(f"Required check is not successful: {name}")

    state = "ready_for_human_approval" if not reasons else "blocked"
    return {
        "ready_for_human_approval": not reasons,
        "state": state,
        "approval_count": approval_count,
        "required_approval_count": required_approvals,
        "reasons": reasons,
        "automatic_merge_permitted": False,
    }
