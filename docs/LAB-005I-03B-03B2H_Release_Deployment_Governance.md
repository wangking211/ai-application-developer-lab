# LAB-005I-03B-03B2H — Release & Deployment Governance

## 1. Objective

Extend the AI Software Team from an approved GitHub PR merge into a governed
software delivery lifecycle. Release, deployment and operations are distinct
capabilities with separate identities, approvals, credentials and audit
records.

This phase starts with release governance. Production deployment is not
automatically enabled by a successful merge or release.

## 2. Product boundary

- **SoftwareRun** owns the unit of AI-assisted engineering work: request,
  plan, execution, quality evidence, independent review, publication and merge.
- **Release Governance** turns one verified merged commit into an immutable,
  versioned release candidate and then a formal release.
- **Deployment Governance** promotes a release artifact into a named
  environment using an approved strategy.
- **Operations Governance** observes deployed versions, evaluates health,
  manages incidents and proposes or executes an explicitly authorized rollback.

These should be separate MindOS Software Factory Packs backed by shared
platform primitives. Do not turn each team into a separate deployment or
credential service unless scaling/security requires it.

## 3. State machines

### Release

`draft → candidate → verification_pending → awaiting_release_approval → approved → published`

Terminal or exception states:
- `rejected`
- `verification_failed`
- `revoked`
- `publication_needs_reconciliation`

### Deployment

`requested → policy_check → awaiting_environment_approval → deploying → health_verification → succeeded`

Exception states:
- `blocked`
- `failed`
- `rollback_pending`
- `rolled_back`
- `needs_reconciliation`

A published release is immutable. A deployment failure never rewrites or
deletes the release record.

## 4. Release candidate identity and provenance

A candidate must pin all of the following:

- tenant, product, project and SoftwareRun identifiers;
- GitHub repository, PR number, reviewed head SHA and merge commit SHA;
- release version, tag name and target channel;
- CI workflow run IDs and conclusions tied to the exact merge commit;
- build workflow identity, build recipe version and source tree digest;
- artifact names, immutable storage locations, media types, sizes and SHA-256;
- SBOM digest, dependency/license scan results and security scan results;
- release notes source and generated release notes;
- creator, approver, approval reason and timestamps.

Never treat a mutable branch, a PR URL, or a "latest" artifact as provenance.
The merge commit SHA is the source identity. Artifact SHA-256 is the output
identity. Both must be persisted.

## 5. Verification gates

Before a candidate may request release approval:

1. GitHub confirms the PR is merged.
2. Persisted merge commit SHA matches the verified GitHub merge receipt.
3. Required CI runs are completed successfully for the exact merge commit.
4. Build is reproducible or at least has a recorded immutable build identity.
5. Artifact digest is computed after upload and verified after retrieval.
6. SBOM exists and is linked to the artifact digest.
7. Dependency, license and vulnerability policy checks pass or have documented
   exceptions with an accountable approver.
8. Release notes identify user-visible changes, compatibility and known risks.
9. Version and tag are unique within the product/repository release namespace.

Missing or unavailable evidence fails closed. A green workflow on a different
commit does not satisfy the gate.

## 6. Independent release approval

The release approver must:
- belong to the tenant or be a platform administrator;
- hold `release_approver`;
- differ from the SoftwareRun requester, code reviewer and merge approver;
- approve the exact candidate ID, version, merge commit SHA and artifact
  digest;
- provide a non-empty reason and explicit confirmation.

Approval is immutable. Any change to source SHA, artifact digest, SBOM,
version, release notes or verification evidence invalidates the approval and
requires a new candidate revision and approval.

## 7. Publishing

Publishing creates an immutable release record and a provider release/tag.
The provider adapter has a separate credential from PR merge:

- Merge App: Pull requests: write only.
- Release App: Contents: write only where required to create a tag/release,
  with repository allowlist. No deployment or administration write.
- Artifact storage: narrowly scoped write/read to a release-specific bucket
  or object prefix; never expose storage credentials to Agents.

The release provider must support create-only semantics and verify the remote
tag points to the exact merge commit. If a publish request times out, reconcile
the remote tag/release before retrying. Never create a second tag with a
different commit under the same version.

## 8. Deployment governance

Deployment is a separate explicit operation referencing a published release
ID and immutable artifact digest.

Environment policy:
- development: automated deployment may be allowed by tenant policy;
- staging: approval or policy gate plus smoke and integration tests;
- production: distinct `deployment_approver`, protected environment and
  explicit confirmation.

Supported strategies should be introduced incrementally:
1. recreate / rolling deployment;
2. canary with a bounded traffic percentage and observation window;
3. blue-green promotion with health gate and quick traffic reversal.

Each deployment records environment, cluster/service identity, artifact
digest, configuration revision, strategy, rollout steps, actor, approvals,
health observations and final outcome. Secrets and runtime environment
values are referenced by secret-manager identifiers, never copied into logs
or task records.

## 9. Health, incidents and rollback

Health gates are product-specific, server-configured policies. At minimum
they should support:
- readiness/liveness and smoke checks;
- error rate, latency and saturation thresholds;
- dependency and queue health;
- business-level synthetic checks where available;
- observation window and minimum sample size.

Rollback is a new audited deployment operation referencing the prior known
good release. It does not mutate release history. Production rollback requires
a policy-defined emergency authorization path, reason, incident link and
post-action review. Automatic rollback is permitted only when the environment
owner has explicitly enabled a bounded policy and the rollback target is
verified.

## 10. API outline

Release:
- `POST /api/admin/releases/candidates`
- `GET /api/admin/releases/{release_id}`
- `POST /api/admin/releases/{release_id}/verify`
- `POST /api/admin/releases/{release_id}/approve`
- `POST /api/admin/releases/{release_id}/publish`
- `POST /api/admin/releases/{release_id}/reconcile`

Deployment:
- `POST /api/admin/releases/{release_id}/deployments`
- `GET /api/admin/deployments/{deployment_id}`
- `POST /api/admin/deployments/{deployment_id}/approve`
- `POST /api/admin/deployments/{deployment_id}/reconcile`
- `POST /api/admin/deployments/{deployment_id}/rollback`

Every operation is tenant-scoped, authenticated, idempotent and audited.
Agent tools may prepare candidates and evidence; they cannot approve or
publish a production release, nor deploy to production.

## 11. Persistence model

Prefer explicit relational records with immutable event/audit history:

- `software_release_candidates`
- `software_release_artifacts`
- `software_release_verifications`
- `software_release_approvals`
- `software_releases`
- `software_deployments`
- `software_deployment_events`
- `software_deployment_approvals`

Use tenant-scoped unique constraints for product/version and repository/tag.
Store external provider IDs and immutable digests. Do not store secret values.
Use an outbox for provider side effects and reconciliation workers for
ambiguous network outcomes. Do not use an in-memory queue as the production
source of truth.

## 12. Implementation sequence

### H1 — Release Candidate & Provenance
- relational schema and migrations;
- candidate creation from a merged SoftwareRun;
- merge receipt and CI provenance verification;
- artifact/SBOM manifest contract;
- version allocation and immutable candidate revision.

### H2 — Verification & Independent Release Approval
- policy engine and fail-closed verification;
- separate release approver role;
- immutable approval and invalidation rules;
- tenant-scoped API, UI and audit history.

### H3 — Release Provider & Reconciliation
- separate Release App adapter;
- create-only GitHub tag/release publishing;
- remote tag target verification;
- outbox, idempotency and ambiguous-outcome reconciliation.

### H4 — Deployment Environments
- environment registry and policy;
- deployment adapter contract;
- development/staging deployment and smoke checks;
- protected production approvals.

### H5 — Progressive Delivery & Operations
- rolling/canary/blue-green strategies;
- health gates and observation windows;
- incident integration and rollback;
- operational dashboard, audit and post-incident review.

## 13. Acceptance criteria

- A candidate cannot be created from an unmerged or mismatched SoftwareRun.
- CI provenance must reference the exact merge commit.
- Artifact digests are immutable and re-verified.
- A release approval cannot be reused after candidate content changes.
- Requester, code reviewer and merge approver cannot approve release.
- Release publishing never deploys by itself.
- A duplicate publish request cannot create a conflicting tag.
- An ambiguous publish result is reconciled before retry.
- Production deployment requires a distinct deployment approver.
- Rollback is a new deployment event and preserves full history.
- Tenant isolation, authorization, audit, idempotency and failure recovery
  have unit, API and PostgreSQL integration coverage.

## 14. Current G-stage activation dependency

The G-stage Runtime wiring and CI tests are complete. A real GitHub App merge
has not yet been executed. Before enabling the first live merge, configure
separate read/merge installations in a dedicated non-production repository,
verify branch protection and required checks, and complete the activation
checklist in
`LAB-005I-03B-03B2G_Runtime_Wiring.md`.

Do not enable H3 publishing or H4 production deployment until G-stage live
merge acceptance has been signed off.
