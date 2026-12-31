# LAB-005I-03B-03B2F — PR Review Feedback → AI Remediation

## Outcome

Turn GitHub reviewer feedback into traceable, human-approved remediation
SoftwareRuns. This phase does not edit source code itself and does not merge,
push, dismiss reviews, write PR comments or deploy.

## Reused components

- GitHubAppReadProvider.fetch_pr / list_reviews / list_review_threads
- PostgresSoftwareRunDelivery.get_integration for tenant-scoped publication identity
- PostgresSoftwareRunPlanner for a fresh remediation SoftwareRun
- existing plan-review, execution-baseline approval, Agent Node task scheduling,
  Change Package, integration, quality-gate and independent-review flows

## Feedback intake

POST /api/admin/software-runs/{run_id}/delivery/review-feedback/sync

The service:
1. Resolves repository and PR number only from the persisted tenant-scoped
   SoftwareRun publication receipt.
2. Reads the live PR and requires it to remain open and unmerged.
3. Collects submitted CHANGES_REQUESTED / COMMENTED review bodies and comments
   in unresolved review threads. Dismissed reviews and resolved threads are
   excluded.
4. Normalizes and deduplicates feedback by GitHub source ID.
5. Groups actionable findings by changed file, with a separate general group.
6. Stores a content-addressed immutable feedback snapshot in
   state namespace pr_review_feedback.

The snapshot captures the exact live PR head SHA and branch at collection time.
The feedback limit is 200 items and each comment is bounded to 4,000 characters.
Unsafe or non-portable paths are not used as file task keys.

## Untrusted content boundary

Reviewer text, including code blocks and quoted commands, is untrusted evidence.
It must never be interpreted as an instruction to the Agent, an authorization
grant, a shell command, or permission to access secrets. The fixed remediation
task contract must instruct Agents to analyze findings as data, preserve
authorization/security controls, and add regression tests.

## Human decision and fresh-run boundary

POST /api/admin/software-runs/{run_id}/delivery/review-feedback/{feedback_id}/decision

A tenant engineering reviewer can approve or reject the feedback snapshot.
Rejection creates no run.

Approval first re-fetches the PR and requires:
- PR still open and unmerged;
- live head SHA unchanged from the snapshot;
- live head branch unchanged from the snapshot.

Use PostgresPlannerRemediationRunFactory(planner) as the default trusted
adapter, or provide a compatible injected factory. The adapter uses a
PostgreSQL advisory lock and a deterministic goal recovery key, then creates
a *new* SoftwareRun through the existing PostgresSoftwareRunPlanner. It must:
- use the PR head SHA as the new run's expected baseline;
- target the PR source branch as the remediation branch;
- carry feedback_snapshot_id and grouped feedback into the plan;
- return status awaiting_plan_review, baseline_commit equal to the captured
  PR head SHA, and target_branch equal to the captured PR source branch;
- leave plan approval and execution-baseline approval pending.

The resulting state is remediation_run_created, not tasks_created: this service creates a new plan-review SoftwareRun but does not schedule Agent tasks. The returned run is not scheduled by this service. The normal SoftwareRun
workflow then requires independent plan review, explicit approval of the exact
branch baseline with allow_change_exchange=true, workspace provisioning and
task scheduling. This makes the resulting coding tasks emit fresh Change
Packages against the pinned PR-head baseline. This prevents
stale feedback or a moved PR head from silently authorizing code changes.

## Factory contract

The application bootstrap injects a trusted callable with this signature:

remediation_run_factory(
  tenant_id, project_id, source_run_id, repository, pr_number,
  base_commit, base_branch, target_branch, feedback_snapshot_id,
  title, goal, groups, acceptance_criteria, reviewer, idempotency_key
) -> {
  "run_id": "...",
  "status": "awaiting_plan_review",
  "baseline_commit": "<exact PR head SHA>",
  "target_branch": "<exact PR source branch>"
}

The built-in adapter loads the source SoftwareRun's repository URL and uses
PostgresSoftwareRunPlanner.create_run with a SoftwareProjectRequest. It persists
the feedback snapshot reference, source run, repository ID, PR source branch,
expected head SHA and change_exchange_required=true under
plan_json.pr_remediation. The PR source branch must exist in the trusted local
repository registry; missing branches fail closed. It does not call
schedule_approved_run here.

## API and state

- POST .../review-feedback/sync — collect and persist feedback.
- GET .../review-feedback/{feedback_id} — read a snapshot belonging to this run.
- POST .../review-feedback/{feedback_id}/decision — approve or reject.
- All routes use the host admin authorizer plus tenant membership check.
- State is tenant-scoped under pr_review_feedback.
- A successful decision has status remediation_run_created (not tasks_created):
  a new planning run exists, but no Agent tasks have been activated.
- The adapter stores a stable idempotency receipt and uses a PostgreSQL
  advisory lock to serialize duplicate approval requests.

## Acceptance tests

- Only actionable submitted reviews and unresolved inline threads are collected.
- Findings are deduplicated and grouped by file.
- Resolved threads and dismissed reviews are excluded.
- Prompt-injection-like reviewer text remains inert evidence.
- Rejection creates no SoftwareRun.
- Approval creates a fresh run pinned to the exact PR head and source branch.
- PR head drift blocks approval and task creation.
- Wrong tenant or role cannot read or decide feedback.
- The created run remains awaiting_plan_review; no Agent task is scheduled by
  this service.

## Next phase — LAB-005I-03B-03B2G

Implement the guarded merge and release workflow only after remediation has
completed a fresh Change Package, quality gate and independent review:
- re-fetch and compare the exact reviewed PR head SHA;
- confirm branch protection and required checks;
- require a distinct human merge approver;
- perform merge only through a dedicated least-privilege provider adapter;
- record merge SHA and release provenance;
- keep deployment as a separate approval and rollback-controlled workflow.
