# LAB-005I-03B-03B2H1 — Release Candidate & Provenance Manifest

## Goal

Create an immutable, tenant-scoped Release Candidate only from a SoftwareRun
whose GitHub PR has been merged and whose persisted merge receipt is complete.
Pin source, build workflow, artifact and SBOM identities before introducing
verification and approval in H2.

This increment does not upload binaries, publish GitHub Releases, create tags,
approve releases or deploy environments.

## Implementation

- `lab_app/agent/software_release.py`
  - Semantic Versioning 2.0.0 validation.
  - Stable candidate identity derived from tenant + project + version.
  - Atomic create-only persistence through `PostgresStateStore.claim_once`.
  - Immutable candidate content fingerprint.
  - Tenant-scoped candidate retrieval.
  - Rejects any SoftwareRun that is not in `merged` state.
  - Verifies the persisted publication receipt, PR head SHA, merge commit SHA,
    merge operation ID and human merge approver.
  - Fetches the referenced GitHub Actions run through the read-only GitHub App
    provider and verifies repository, run ID, completed status, successful
    conclusion and exact merge commit SHA.
  - Validates artifact names, URI, media type, size and SHA-256.
  - Validates SPDX JSON / CycloneDX JSON SBOM URI and SHA-256.
- `lab_app/agent/github_app_provider.py`
  - Adds `fetch_workflow_run`, a read-only GitHub Actions provenance lookup.
- `lab_app/agent/software_run_delivery_api.py`
  - Adds tenant-scoped create and get candidate endpoints.
- `lab_app/agent/software_run_merge_runtime.py`
  - Wires the Release Candidate service into the trusted host runtime, reusing
    only the read-only GitHub App provider for build evidence.
- `tests/test_software_release_candidate.py`
  - Covers merged-run gate, exact commit match, remote workflow verification,
    SemVer/tag, digest validation, immutability and idempotency.

## API

### Create candidate

`POST /api/admin/software-runs/{run_id}/release-candidates`

Example request:

```json
{
  "tenant_id": "tenant-a",
  "version": "1.2.3",
  "channel": "stable",
  "tag_name": "v1.2.3",
  "build_provenance": {
    "workflow_run_id": 1234,
    "workflow_url": "https://github.com/acme/app/actions/runs/1234",
    "workflow_name": "release-build",
    "conclusion": "success",
    "source_sha": "<40-character merge commit SHA>",
    "recipe_version": "build-v2"
  },
  "artifacts": [
    {
      "name": "app-linux-amd64.tar.gz",
      "uri": "s3://release-artifacts/acme/app/1.2.3/app-linux-amd64.tar.gz",
      "sha256": "<64-character lowercase SHA-256>",
      "size_bytes": 1024,
      "media_type": "application/gzip"
    }
  ],
  "sbom": {
    "uri": "s3://release-artifacts/acme/app/1.2.3/sbom.spdx.json",
    "sha256": "<64-character lowercase SHA-256>",
    "format": "spdx-json"
  },
  "release_notes": "Release notes..."
}
```

The placeholders above must be replaced with real evidence. The build
workflow URL must identify the same repository and workflow run. The GitHub
read App must have Actions: read permission on the repository.

### Get candidate

`GET /api/admin/release-candidates/{candidate_id}?tenant_id={tenant_id}`

Both endpoints require the host's trusted authentication dependency and
tenant-scoped administration authorization. Agent Node credentials cannot
call these routes.

## Candidate immutability and version uniqueness

Candidate ID is deterministic for tenant + project + version. The state store
uses an atomic create-only idempotency claim. Repeating the exact request
returns the existing candidate. Reusing the same version with different
candidate content fails; the existing record is never overwritten.

Candidate fingerprint covers the source receipt, build provenance, artifact
manifest, SBOM and release notes. Creation time is excluded from the fingerprint
to preserve idempotency across retries.

## Artifact and SBOM contract

Artifacts are external immutable objects; the database stores metadata only.
Supported URI schemes: HTTPS, S3, GCS, Azure Blob and the platform's
`artifact://` namespace. The URI must identify a durable object, not a
mutable `latest` alias.

Every artifact requires a unique name, media type, positive byte size and
lowercase SHA-256. The SBOM must use SPDX JSON or CycloneDX JSON and carry its
own SHA-256 digest.

**Important limitation:** H1 validates the declared artifact and SBOM metadata
but does not download the object bytes to recompute their hashes. H2 must
retrieve each object through a trusted artifact-storage adapter, recompute the
digest and compare the actual byte size before the candidate can be approved.
The object storage adapter and build/upload pipeline are not part of this
increment.

## GitHub App permissions

The existing Read App must include Actions: read in addition to the read
permissions needed for PR/review/check evidence. The Merge App remains
Pull requests: write only. Do not add Actions write, Contents write or
deployment permissions to either app.

## Tests

```bash
python -m unittest tests.test_software_release_candidate -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest tests.test_github_app_provider -v
python -m unittest discover -s tests -v
```

PostgreSQL persistence and the host API are exercised by the repository CI.
The unit tests use SQLiteStateStore for fast deterministic idempotency tests.

## H1 acceptance

- [x] Candidate creation requires merged SoftwareRun and persisted merge receipt.
- [x] Merge commit SHA and reviewed PR head SHA are pinned separately.
- [x] Build workflow is fetched from GitHub and checked against exact repository,
      run ID, completed status, success conclusion and merge commit SHA.
- [x] Semantic version and matching `v{version}` tag are validated.
- [x] Artifact and SBOM manifests require immutable URI and SHA-256.
- [x] Same version cannot be silently overwritten.
- [x] Candidate is tenant-scoped and retrievable through authenticated API.
- [ ] Verify actual artifact and SBOM bytes against manifest digests — H2.
- [ ] Verify CI checks, vulnerability/license policy and release approval — H2.
- [ ] Publish GitHub tag/release — H3.

## Operational note

A successful H1 candidate response means the source and build metadata passed
the defined checks and an immutable candidate record was created. It does not
mean the artifact bytes were downloaded and verified, the release was approved,
or a GitHub Release was published.
