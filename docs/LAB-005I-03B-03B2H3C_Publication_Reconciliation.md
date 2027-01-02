# LAB-005I-03B-03B2H3C — Publication Reconciliation

## Purpose

H3C adds a read-only reconciliation service for durable H3B publication
operations. It resolves uncertainty after a process crash, HTTP timeout, or
lost local completion receipt by comparing immutable local operation evidence
with the actual GitHub tag and Release.

Reconciliation never creates, updates, moves, or deletes GitHub resources.
Missing resources are reported as retryable; an operator must explicitly call
the H3B publish endpoint to resume publication.

## Reconciliation states

| State | Meaning | Operator action |
|---|---|---|
| `tag_missing` | Operation claim exists, remote tag absent | Review operation, then explicitly retry publish |
| `release_missing` | Exact tag exists, Release absent | Review operation, then explicitly retry publish |
| `blocked` | Remote tag or Release conflicts with approved operation | Stop; investigate; never move/overwrite |
| `published` | Exact tag and Release are present and match | No action |
| `drifted` | A previously completed publication is now missing or inconsistent | Escalate; do not auto-repair |

## Reconciliation algorithm

1. Load the tenant-scoped immutable publication operation.
2. Read the existing Git tag by exact tag name.
3. Read the GitHub Release by exact tag name.
4. Verify tag ref, lightweight commit object type and exact target SHA.
5. Verify release tag, release ID, non-draft state, canonical GitHub URL and
   expected prerelease flag.
6. Persist a deterministic, immutable reconciliation snapshot.
7. If remote state is complete but the local `published` event is missing,
   recover the immutable publication receipt from the operation and remote
   evidence. Do not create any GitHub resource.
8. If a previously published remote resource disappears or changes, report
   `drifted`; never silently recreate or overwrite it.

Reconciliation snapshots are idempotent for identical observed state and
operation identity. A changed remote state produces a different snapshot.

## API

- `POST /api/admin/release-publications/{operation_id}/reconcile`
  - Body: `tenant_id`.
  - Requires tenant administration access.
  - Performs read-only GitHub checks and stores a reconciliation snapshot.
- `GET /api/admin/release-reconciliations/{reconciliation_id}?tenant_id=...`
  - Reads a prior tenant-scoped reconciliation snapshot.

Both endpoints fail closed with 503 if the Release Publisher and Release App
provider are not configured. The existing H3B publish endpoint remains the
only operation that can create a tag or GitHub Release.

## Runtime

The reconciliation service is wired only when H3B publisher and dedicated
Release App provider are configured. It is exposed as
`runtime.release_reconciliation_service` and
`app.state.software_release_reconciliation_service`.

## Tests

```bash
python -m unittest tests.test_software_release_reconciliation -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest discover -s tests -v
```

Tests cover missing tag, missing release, successful recovery of a lost
completion receipt, tag conflict, post-publication drift and idempotent
snapshots. Fakes assert that reconciliation never invokes create methods.

## Acceptance

- [x] Tenant-scoped read-only reconciliation.
- [x] Distinguish missing tag, missing Release, conflict, published and drifted.
- [x] Validate exact lightweight tag SHA and Release metadata.
- [x] Recover a lost local published receipt from verified remote state.
- [x] Persist immutable and idempotent reconciliation snapshots.
- [x] No remote mutation in reconciliation code.
- [x] Runtime wiring and fail-closed API.
- [ ] Scheduled stale-operation discovery and alert delivery.
- [ ] H3D release dashboard, audit timeline and operator actions.
