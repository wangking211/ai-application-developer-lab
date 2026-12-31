# LAB-005I-03B-03B2C — Durable integration and quality gates

## Scope

This stage adds a server-side delivery orchestrator. It does not give Agent Nodes
permission to read other nodes' packages, merge code, publish branches, or approve
their own work. The existing integration executor remains the only file-replay implementation.

## Composition

- PostgresSoftwareRunDelivery persists one integration record per
  (tenant_id, run_id) and immutable code-review evidence.
- prepare_integration requires SoftwareRun status
  awaiting_change_review, an approved immutable Git baseline, and the explicit
  change_exchange_approved=true opt-in. It verifies every planned coding task
  is succeeded, retrieves packages through the scoped terminal-receipt API,
  then calls the trusted integration executor.
- A conflict is durable and blocks testing. The service never tries an
  automatic textual merge. ready_for_test is verified against the approved
  baseline and stored with its integration workspace identity.
- run_quality_gate can run only a registered ContainerTestRunner profile.
  A pass requires process-root exit, normal container exit, container exit
  verification and container removal verification. Failure cannot reach review;
  missing/uncertain process evidence moves the run to reconciliation.
- decide_code_review requires a distinct non-requester principal with
  code_reviewer, engineering_lead, or platform_admin. The decision stores a
  SHA-256 digest of package IDs, test evidence and reviewer decision.
- release_integration_workspace requires an approved or rejected review.
  Audit metadata remains after cleanup.
- install_software_run_delivery_api mounts tenant-scoped admin routes. It must
  receive the host application's trusted admin_authorizer; never expose it
  with a permissive development authorizer.

## State progression

awaiting_change_review → integrating →
awaiting_quality_gate → testing → awaiting_code_review →
approved_for_publish

Alternative terminal/hold states:
- integration_conflict: operator must resolve conflicting work and submit a
  new, explicitly reviewed change set; no automatic overwrite.
- quality_failed: fix and rerun under a separately authorized remediation
  workflow; no code review is allowed.
- delivery_needs_reconciliation: an integration or test process ended
  ambiguously. Do not retry blindly; inspect the durable integration record,
  worktree and process/container state first.
- delivery_rejected: independent reviewer rejected the integrated result.

PostgresSoftwareRunPlanner.refresh_run_status preserves delivery-stage states
instead of resetting them based on the already-completed Agent Task DAG.

## Admin API

All routes require tenant scope from the host's trusted authorizer:

- GET /api/admin/software-runs/{run_id}/delivery?tenant_id=...
- POST /api/admin/software-runs/{run_id}/delivery/integrate
  body: {"tenant_id":"...","repository_id":"..."}
- POST /api/admin/software-runs/{run_id}/delivery/test
  body: {"tenant_id":"...","profile_id":"<registered-profile>"}
- POST /api/admin/software-runs/{run_id}/delivery/review
  body: {"tenant_id":"...","approved":true,"comment":"..."}
- POST /api/admin/software-runs/{run_id}/delivery/release-workspace
  body: {"tenant_id":"...","confirm_review_completed":true}

The application must construct the delivery service with its trusted
PostgresStateStore, PostgresAgentTaskQueue, tenant-registered WorkspaceManager,
and allowlisted ContainerTestRunner, then mount the API using the normal
authentication dependency.

## Important boundaries

- Integration attempts are single-shot. If a process stops while state is
  integrating or testing, the service blocks automatic replay and requires
  operator reconciliation. This avoids duplicate worktrees or treating
  incomplete evidence as a pass.
- This stage does not create commits, push branches, open PRs, merge, deploy,
  or release artifacts. approved_for_publish means reviewed and eligible for
  a separately implemented Git-provider publication adapter; it is not a
  publication action.
- Conflict repair, PR publication, signed provenance, DLP/secret scanning,
  retention policy, and production deployment are later work.
- Test profile identifiers must be provisioned by trusted server code. Never
  accept arbitrary image names, shell commands, mounts or environment overrides
  from the API request.
