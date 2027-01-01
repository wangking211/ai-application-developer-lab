# LAB-005I-03B-03B2H2 — Artifact Verification & Independent Release Approval

## Objective

Advance an immutable H1 candidate through two separate gates:

1. Verify the actual artifact and SBOM bytes against the candidate's immutable
   SHA-256 and size metadata, then run SBOM and security/license policy checks.
2. Require a distinct human `release_approver` to approve the exact candidate
   revision and a specific successful verification record.

A successful H2 approval does not publish a GitHub Release or deploy software.
Those actions remain H3 and H4.

## Components

- `lab_app/agent/software_release_governance.py`
  - Uses injected artifact verifier, SBOM validator and policy evaluator.
  - Recomputes artifact and SBOM SHA-256 through the artifact adapter.
  - Compares artifact size to the immutable manifest.
  - Fails closed on missing, malformed, mismatched or unavailable evidence.
  - Persists each verification attempt as an immutable tenant-scoped record.
  - Approves only a passed verification bound to the exact candidate fingerprint.
  - Enforces independent `release_approver` identity.
  - Uses create-only atomic claims for approval; retries cannot overwrite it.
- `software_run_delivery_api.py`
  - Adds tenant-scoped verify, verification-read, approve and approval-read routes.
- `software_run_merge_runtime.py`
  - Accepts the three trusted verification adapters as optional host injections.
  - If any adapter is configured, all three must be configured.
  - If adapters are absent, verification/approval endpoints return 503 rather
    than pretending the candidate has been verified.
- Candidate provenance records requester, code reviewer and merge approver IDs
  so H2 can enforce separation of duties.

## Adapter contracts

### Artifact verifier

The host injects an object with:

```python
class ArtifactVerifier:
    def verify(self, *, tenant_id, candidate_id, uri,
               expected_sha256, expected_size_bytes) -> dict:
        # Fetch the object through trusted storage credentials.
        # Stream bytes, recompute SHA-256 and count actual bytes.
        return {"sha256": "<actual lowercase digest>", "size_bytes": 123}
```

For the SBOM, `expected_size_bytes` is `None`; the actual size is still
required and recorded. The adapter must allow only approved storage schemes,
buckets and tenant prefixes. It must reject redirects to unapproved hosts,
path traversal, oversized objects and mutable aliases. Do not use arbitrary
URL fetches or forward cloud credentials to Agent Nodes.

### SBOM validator

The host injects `validate(tenant_id, candidate_id, uri, format,
expected_sha256)`. It must parse the already digest-verified object, validate
the SPDX JSON or CycloneDX JSON schema, and return a JSON-serializable object
with `valid: true` and useful summary metadata such as package count and
validation tool/version. Invalid or unsupported SBOMs fail the gate.

### Policy evaluator

The host injects `evaluate(candidate, artifact_checks, sbom_validation)`.
It returns `passed: true|false`, a non-empty `policy_version`, and a
JSON-serializable findings list. Policy must include configurable dependency
vulnerability severity thresholds, license allow/deny rules, prohibited
packages, artifact type/size rules and documented exception requirements.
A policy exception must never be silently treated as a pass.

## API

All routes require the trusted host authentication dependency and tenant
administration authorization.

- `POST /api/admin/release-candidates/{candidate_id}/verify`
  - Body: `{"tenant_id": "tenant-a"}`
  - Creates a new immutable verification attempt.
- `GET /api/admin/release-verifications/{verification_id}?tenant_id=...`
  - Reads one tenant-scoped verification attempt.
- `POST /api/admin/release-candidates/{candidate_id}/approve`
  - Body: `tenant_id`, `verification_id`, `confirm_approval: true`,
    and a non-empty human `reason`.
- `GET /api/admin/release-candidates/{candidate_id}/approval?tenant_id=...`
  - Reads the immutable release approval.

The authenticated principal, never the request body, supplies the approver
identity, roles and tenant membership.

## Approval rules

Approver must:
- belong to the candidate tenant or be a platform administrator;
- hold `release_approver`, or be an explicitly trusted platform administrator;
- differ from the candidate's requester, code reviewer and merge approver;
- approve the exact candidate content SHA-256;
- reference a `passed` verification for that same candidate fingerprint;
- provide explicit confirmation and a non-empty reason.

Approval is create-only. A second request with the same approver, reason and
verification is idempotent. A changed reason, actor or verification cannot
overwrite the first approval. To correct an approved candidate, create a new
version/candidate; do not mutate an approved candidate.

## Persistence

H2 uses two append-only namespaces in the durable state store:

- `software_release_verifications`: one record per attempt, including
  candidate fingerprint, artifact checks, SBOM validation, policy version,
  findings, status and safe error code.
- `software_release_approvals`: one immutable approval per candidate ID.

The candidate record itself remains immutable. Verification and approval are
separate records, avoiding a mutable candidate status field that could
invalidate its content fingerprint.

## Failure behavior

- Storage unavailable, timeout, digest mismatch or byte-size mismatch:
  verification is `failed`.
- Invalid SBOM or policy failure: verification is `failed`.
- Adapter exception: persist only the exception class as `error_code`; never
  persist credentials, raw URLs with signed query strings, stack traces or
  object contents.
- Approval without a passed verification: 403.
- Approval by requester, code reviewer or merge approver: 403.
- Duplicate approval with altered contents: 422.
- Missing adapters: 503.

A failed verification remains in history. A later retry creates a new
verification ID; it does not rewrite the previous evidence.

## Tests

```bash
python -m unittest tests.test_software_release_governance -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest tests.test_software_release_candidate -v
python -m unittest discover -s tests -v
```

Unit tests use fake storage/scanner/policy adapters and SQLiteStateStore to
exercise the contract. Production acceptance additionally requires PostgreSQL,
the real approved object-storage adapter, SBOM parser, policy engine and
tenant-scoped SSO/RBAC.

## Acceptance criteria

- [x] Artifact and SBOM digest/size verification contract.
- [x] SBOM validation and security/license policy adapter contracts.
- [x] Immutable per-attempt verification records.
- [x] Independent release approver and three-way separation of duties.
- [x] Approval bound to exact candidate fingerprint and passed verification.
- [x] Create-only approval with idempotent retry and conflict rejection.
- [x] Missing adapters fail closed with HTTP 503.
- [ ] Real object-storage adapter and production policy configuration.
- [ ] Live artifact tampering test against non-production object storage.
- [ ] Security/license exception workflow and audit integration.
- [ ] H3 provider publishing gate.

## Security boundary

No artifact storage credentials, signing keys, registry credentials or
deployment credentials are provided to Agent Nodes. Agents may propose
release notes and candidate metadata; only the trusted server verifies bytes,
evaluates policy and records human approval.
