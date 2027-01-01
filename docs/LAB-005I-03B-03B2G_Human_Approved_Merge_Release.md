# LAB-005I-03B-03B2G — Human-approved Merge & Release

## Goal

Implement a separately authorized, auditable, SHA-pinned GitHub Pull Request
merge. This phase merges an approved PR only. It does not deploy, release a
customer-facing version, or delete/release the integration workspace.

## Architecture

- `GitHubAppReadProvider`: fetches PR state, reviews, unresolved threads,
  checks, workflow runs and branch protection.
- `GitHubAppMergeProvider`: dedicated write adapter exposing only
  `merge_pull_request`; it sends GitHub's expected-head SHA guard.
- `SoftwareRunPRMergeService`: validates independent approvals, refreshes all
  readiness evidence, claims an idempotent merge operation, calls the merge
  adapter, persists provenance and supports explicit reconciliation.
- `PostgresStateStore.claim_once` / `SQLiteStateStore.claim_once`: atomic
  create-only idempotency claim. Existing claims are never overwritten by a
  retry.
- `software_run_delivery_api`: tenant-scoped merge and reconciliation routes.

## Authorization

The trusted principal must:
- belong to the requested tenant, or be a platform administrator;
- hold the `merge_approver` role, or be a platform administrator;
- be different from the SoftwareRun requester;
- be different from the independent SoftwareRun code reviewer.

A prior independent code-review approval and a persisted GitHub PR publication
with status `pull_request_open` are mandatory. The merge action itself requires
`confirm_merge=true` and a non-empty human reason. Agent Node credentials do
not satisfy this authorization contract.

## Fail-closed preflight

Immediately before calling GitHub, the service:
1. Calls the existing PR lifecycle synchronizer to refresh the live PR.
2. Requires readiness to pass, including open/non-draft PR, exact reviewed
   manifest head, no unresolved review threads, required reviewer approvals,
   no active changes-requested review, branch protection and required checks.
3. Re-fetches the PR after synchronization.
4. Requires the PR still open and unmerged, `mergeable=true`, exact same head
   SHA, and exact same base branch as the readiness snapshot.
5. Passes the exact 40-character head SHA to GitHub's merge endpoint. GitHub
   rejects the operation if the PR head changed after the final read.

A missing permission, unavailable protection data, unknown mergeability,
stale SHA, pending/failed required check, or unresolved review blocks merge.

## Provider permissions

Keep read and write installation tokens separate:
- Read installation: only the read permissions required by the existing PR
  lifecycle and branch-protection checks (including Pull requests, Checks,
  Actions, Commit statuses, Contents and Administration read as applicable).
- Merge installation: Pull requests write for the target repositories only.
  Do not grant Contents write, Actions write, Administration write, or
  deployment permissions to the merge adapter unless a separately reviewed
  requirement is introduced.

The merge adapter must remain server-side. Never expose installation tokens,
private keys, or the adapter itself to Agents, task payloads, Skills or logs.

## API

### Merge

`POST /api/admin/software-runs/{run_id}/delivery/merge`

Example request:

```json
{
  "tenant_id": "tenant-a",
  "confirm_merge": true,
  "reason": "Independent review and required CI checks have passed.",
  "merge_method": "squash"
}
```

Supported methods: `squash`, `merge`, `rebase`. Default is `squash`.

### Reconcile ambiguous outcome

`POST /api/admin/software-runs/{run_id}/delivery/merge/{merge_id}/reconcile?tenant_id=tenant-a`

If the GitHub request times out or the application loses its response, the
operation becomes `needs_reconciliation`. Never blindly retry a merge. An
authorized operator re-reads the PR:
- If GitHub confirms it is merged and supplies a merge commit SHA, persist the
  final merge receipt and provenance.
- If it is not merged, set `not_merged_requires_new_approval`. A subsequent
  explicit human request is required before another merge attempt.

## Idempotency and audit

The operation key is bound to tenant, SoftwareRun, exact PR head SHA and merge
method. A duplicate request for a completed merge returns the existing receipt.
A pending or ambiguous operation cannot be replayed.

The operation record is stored in
`software_run_pr_merge_operations`. On confirmed merge, update the persisted
publication, integration and SoftwareRun states to `merged`, and write an
audit record with actor, reason, repository, PR number, reviewed head SHA,
merge commit SHA, method and operation ID.

## State machine

- `merge_pending`
- `merge_requested`
- `merged`
- `blocked`
- `needs_reconciliation`
- `not_merged_requires_new_approval`

No state automatically triggers deployment or workspace deletion.

## Bootstrap

Construct a dedicated writer separately from the read provider:

```python
merge_provider = GitHubAppMergeProvider(
    installation_token_provider=merge_installation_token_supplier,
)
merge_service = SoftwareRunPRMergeService(
    delivery=delivery,
    pr_lifecycle=pr_lifecycle,
    state_store=state_store,
    merge_provider=merge_provider,
    read_provider=read_provider,
)
install_software_run_delivery_api(
    app,
    delivery=delivery,
    pr_lifecycle=pr_lifecycle,
    remediation_service=remediation_service,
    merge_service=merge_service,
    admin_authorizer=admin_authorizer,
)
```

The merge installation token supplier must be configured with only the
Pull requests write permission required for this action. The read provider
continues to use its separate read-only installation.

## Acceptance tests

- Atomic idempotency claims never overwrite an existing operation.
- Only a tenant merge approver or platform administrator can initiate merge.
- Requester and code reviewer cannot approve the merge.
- A false confirmation, failed readiness gate, changed SHA, changed base,
  draft/closed PR or `mergeable != true` blocks the write call.
- GitHub receives the exact expected PR head SHA.
- Duplicate merge requests never invoke the provider twice after success.
- Ambiguous provider outcomes are quarantined and cannot be blindly retried.
- Reconciliation records a confirmed remote merge without a second merge call.
- A confirmed non-merge requires a new explicit human approval.
- Merge updates SoftwareRun provenance and audit state only; no deployment,
  release or workspace cleanup is triggered.

## Next phase — LAB-005I-03B-03B2H

Implement post-merge release governance as a separate state machine:
- verify the persisted merge commit and required CI provenance;
- create a version/release candidate and release notes;
- require a distinct release approver;
- publish release metadata/artifacts without deploying by default;
- add deployment environments, staged rollout, health checks and rollback
  as a separately authorized workflow.
