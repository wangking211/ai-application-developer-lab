# LAB-005I-03B-03B2H3B-02 — Release Publication Hardening

## Scope

This branch hardens the existing H3B Publisher without replacing H3A Provider, H2 Governance, the durable StateStore or the current API wiring.

## Implemented in this branch

### H3B-02A — Independent verification binding

- Publisher now requires the governance adapter to expose `get_verification`.
- The approval must reference a non-empty `verification_id`.
- Publisher reloads that exact verification under the requested tenant.
- It requires exact verification ID, tenant, candidate, candidate fingerprint and `status=passed`.
- These checks occur before the first GitHub Provider call.
- Added negative tests for missing verification reference, failed verification, cross-candidate, cross-tenant and stale fingerprint.

### H3B-02B — Read-after-publish tag integrity and URL validation

- Publisher re-reads the Git tag after Release creation/lookup.
- The final ref must still be the exact lightweight commit ref and point to the approved merge SHA.
- A changed or unverifiable Tag blocks publication.
- Release URL validation now parses the URL and requires HTTPS, exact `github.com` hostname, no userinfo, no query/fragment and a path scoped to the expected repository's Releases.
- Release ID must be a positive integer.
- Added tests for tag drift after Release creation and hostile lookalike GitHub URL host.

### H3B-02C — Derived publication phase status

- `get_publication` derives the visible status from immutable phase records rather than returning only the initial operation claim.
- Supported projections include `tag_verified`, `release_verified`, `published`, `blocked`, `needs_reconciliation` and `provider_rejected`.
- Phase lookups are bounded to known event IDs; no unbounded event scan is required.
- Added a test for exposing the latest verified phase after a provider read failure.

## Files changed

- `lab_app/agent/software_release_publisher.py`
- `lab_app/agent/state_store.py`
- `lab_app/agent/postgres_state_store.py`
- `tests/test_software_release_publisher.py`
- `tests/test_state_store.py`
- `tests/test_postgres_webhook_queue.py`

### H3B-02D — Fenced publication lease

- SQLite and PostgreSQL state stores now expose acquire / renew / release lease operations.
- Lease identity is tenant + namespace + candidate ID.
- A monotonic fencing token is retained across release and reacquisition; releasing a lease expires its row rather than deleting it, so the token cannot reset.
- Publisher uses a unique owner ID, refuses a concurrent active owner, and renews the lease before every GitHub Provider read/write.
- If renewal fails, the publisher fails closed and performs no further GitHub calls.
- SQLite tests cover single owner, renewal ownership, monotonic fencing and stale-owner release rejection.
- PostgreSQL integration tests cover concurrent claim winner, monotonic takeover and owner-scoped renewal.

**Limit:** GitHub's Tag/Release APIs do not accept an external fencing token. The lease serializes cooperating publisher instances and is renewed before each request, but cannot cancel an already in-flight HTTP request if a process is paused beyond lease expiry. Keep Provider HTTP timeouts bounded below the 900-second lease TTL; non-production concurrency/crash tests remain required.

### H3B-02E — Provider failure classification and recovery evidence

- Every GitHub Provider call now passes through the lease-renewing adapter.
- HTTP 408/409/425/429 and 5xx failures, plus transport/unknown failures, record an immutable `needs-reconciliation` phase.
- Other explicit HTTP failures record `provider-rejected`.
- Failure evidence records only provider method, exception type and HTTP status; raw provider messages and possible secret-bearing response text are not persisted.
- Create-tag / create-release response-loss tests verify read-after-write reconciliation rather than blind duplicate creation.
- A recovered operation can still reach `published`; the earlier failure evidence remains append-only.

### H3B-02F — Publisher authorization regression matrix

Added explicit tests for:
- publisher tenant membership mismatch;
- malformed roles claim;
- blank trusted publisher identity;
- platform-admin cross-tenant authorization;
- existing separation-of-duties and release_publisher role checks.

All denied authorization paths assert that no GitHub Provider call is made.

### H3B-02G — PostgreSQL multi-runtime and crash-recovery coverage

- PostgreSQL integration tests now race distinct owner IDs across separate `PostgresStateStore` instances against the same tenant/candidate lease.
- Tests assert exactly one winner, fencing token increments after expiry, and a crashed/stale owner cannot release the successor's lease.
- The tests run under the existing PostgreSQL 16 GitHub Actions service container when CI executes.

### H3B-02H — Fake Provider fault matrix and live acceptance boundary

- Fake Provider coverage includes successful publish, idempotent retry, conflicting Tag/Release metadata, Tag drift, non-canonical host, lease contention/loss, 401/403-style rejection, 422 validation rejection, 429 rate limiting, transport failure, and lost Tag/Release create responses.
- A real non-production GitHub Release App E2E run is intentionally not simulated. It requires an explicitly configured test repository, least-privilege Release App installation, controlled test candidate and operator-approved test publication.

## Not yet completed

- H3B-02D: SQLite/PostgreSQL fenced lease, renewal before Provider calls, single-writer contention and stale-owner protection (implemented; integration validation pending).
- H3B-02E: provider failure classification, safe immutable recovery evidence and lost-response reconciliation tests (implemented; CI validation pending).
- H3B-02F: publisher identity, role, tenant membership, platform-admin and separation-of-duties regression matrix (implemented; CI validation pending).
- H3B-02G: PostgreSQL multi-runtime lease contention and expired-owner crash recovery integration tests (implemented; CI validation pending).
- H3B-02H: Fake Provider fault matrix (implemented; CI validation pending). Real non-production GitHub Release App E2E remains pending dedicated credentials and operator approval.

### H3B-03A — Dedicated CI acceptance gate

The existing `.github/workflows/python-tests.yml` now includes a focused
`release-publication-hardening` job in addition to the repository-wide test job.

It provisions PostgreSQL 16 and runs:
- `test_software_release_publisher.py` for approval binding, authorization,
  publication idempotency, provider failure classification and recovery.
- `test_state_store.py` for SQLite persistence, lease ownership, renewal,
  monotonic fencing and concurrency.
- `test_postgres_webhook_queue.py` for PostgreSQL queue behavior, multi-store
  lease contention, takeover after expiry and stale-owner rejection.

This job is a repeatable CI gate, not evidence of a successful run. A green
GitHub Actions result is still required before merging.

## Validation status

The GitHub connector confirms the branch commits and file contents. No GitHub Actions run was returned for the latest push commit in the available workflow-run lookup. Therefore tests are **not claimed as executed or passed** in this report. Run locally:

```bash
python -m unittest tests.test_software_release_publisher -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest discover -s tests -v
```

PostgreSQL tests and a real non-production GitHub Release App test remain separate acceptance requirements.

## Safety boundary

H3B remains a release-only service. This work does not add Tag move/delete, branch push, PR merge, GitHub Actions write, binary asset upload or deployment capability.
