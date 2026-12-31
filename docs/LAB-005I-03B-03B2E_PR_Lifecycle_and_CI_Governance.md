# LAB-005I-03B-03B2E — SoftwareRun PR Lifecycle and CI Governance

## Goal

Close the loop after a SoftwareRun opens a GitHub Draft PR: synchronize PR,
review, review-thread and CI state; compare the live PR head against the
server-persisted publication commit; evaluate readiness for human merge
approval; and expose the result to MindOS.

This phase is read-only with respect to GitHub. It does not merge, enable
auto-merge, push commits, modify reviews, change branch protection or deploy.

## Reused capabilities

The implementation reuses existing LAB-005H components rather than building
parallel webhook or synchronization infrastructure:

- GitHubWebhookIngress: HMAC verification, repository-to-tenant mapping and
  deduplicated durable event intake.
- GitHubWebhookQueue / GitHubWebhookDispatcher: bounded retry and worker lease.
- GitHubAppReadProvider: installation-token-backed PR, review, thread,
  status-check, workflow-run and branch-protection reads.
- GitHubPullRequestSyncManager: immutable PR snapshot and CI/review state.
- evaluate_pr_readiness: fail-closed merge-readiness policy.

## New SoftwareRun correlation

SoftwareRunPRLifecycle resolves the PR only from the persisted publication
receipt in the tenant-scoped software_run_publications table. It never trusts
a webhook head SHA as the reviewed head. The expected SHA is the persisted
publication commit SHA.

Webhook events can locate a publication using:
- tenant + repository + PR number; or
- tenant + repository + commit SHA for check/status events without a PR number.

The live PR head must still match the approved publication commit. A new head
requires a new Change Package, quality gate and independent review.

## Webhook routing

GitHubWebhookIngress extracts only routing identifiers for:
- pull_request and pull_request_review;
- pull_request_review_comment and pull_request_review_thread;
- check_run and check_suite;
- status;
- issue_comment on pull requests only.

Non-PR issue comments are acknowledged as ignored. The
SoftwareRunPRLifecycle.webhook_handlers() mapping can be passed to the
existing GitHubWebhookDispatcher. The dispatcher must use the durable
PostgreSQL queue in multi-replica deployment, not the SQLite single-process
queue.

## Merge readiness gates

All conditions must pass:
1. PR remains open and is no longer draft.
2. Live PR head SHA equals the immutable SoftwareRun publication SHA.
3. Branch protection can be read successfully.
4. Required review count is known and met.
5. No reviewer has an active CHANGES_REQUESTED review.
6. No unresolved review threads remain.
7. Required status-check policy is known and every required check succeeded.

Unknown branch protection, missing required checks, provider errors, stale
heads, pending or failed CI, or unresolved threads block readiness.

## API

When bootstrapping the delivery API, pass the configured lifecycle service:

install_software_run_delivery_api(app, delivery=..., admin_authorizer=..., pr_lifecycle=...)

- POST /api/admin/software-runs/{run_id}/delivery/pr-sync
  Synchronize live provider state and evaluate merge readiness.
- GET /api/admin/software-runs/{run_id}/delivery/pr-status
  Read the last tenant-scoped lifecycle snapshot.

Both endpoints require the host application's trusted administrator
authorization and tenant membership. A missing lifecycle service returns 503.

## Persisted result

The state store namespace is software_run_pr_lifecycle, keyed by SoftwareRun
ID. It contains publication identity, expected and observed head SHA, PR
snapshot, readiness decision, protection-read error class and sync timestamp.
It contains no installation token, App private key or webhook secret.

## Explicit non-goals

- No automatic merge or auto-merge.
- No auto-remediation task creation in this phase.
- No direct write to GitHub PR comments or review submissions.
- No bypass of GitHub branch protection.
- No deployment or release.

## Next phase — LAB-005I-03B-03B2F

Implement reviewer-feedback-to-remediation workflow:
- normalize requested changes and inline review comments;
- group feedback by file / line / requirement;
- create bounded, traceable remediation tasks for Agent Nodes;
- require a new Change Package and full quality gate after edits;
- invalidate prior approval on any changed head;
- require fresh independent review before readiness can be restored.
