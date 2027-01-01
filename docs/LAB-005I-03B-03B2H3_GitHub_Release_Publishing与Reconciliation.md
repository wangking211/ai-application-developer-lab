# LAB-005I-03B-03B2H3 — GitHub Release Publishing & Reconciliation

## Objective

Publish an H2-approved immutable Release Candidate as a GitHub Release, with a
tag that points to the exact merge commit SHA. Publishing is a separate
privileged server operation; a merged PR or approved candidate does not
automatically publish.

## Security boundary

Use a third, independently permissioned GitHub App installation:

| Identity | Minimum permission | Allowed responsibility |
|---|---|---|
| Read App | PR/checks/actions read; contents/metadata read as needed | Read PR, CI and build evidence |
| Merge App | Pull requests: write only | SHA-pinned PR merge |
| Release App | Contents: write; Metadata: read | Create a Git tag and GitHub Release only |

The Release App must be installed only on allowlisted repositories. It must
not receive Pull requests: write, Actions: write, deployments: write or
administration write. No GitHub App private key or installation token is
exposed to Agent Nodes or stored in task payloads.

The trusted host receives a distinct
`release_installation_token_provider`. Reusing the Merge App token supplier
is rejected.

## Preconditions

Publishing requires all of the following:

1. Candidate exists in the authenticated tenant.
2. Candidate source points to a persisted merged SoftwareRun.
3. H2 verification status is `passed`.
4. Immutable release approval exists for the same candidate fingerprint and
   references that passed verification ID.
5. Candidate version and tag are unique within tenant/project/repository.
6. Candidate source merge commit SHA and repository are valid.
7. Release notes and artifact manifest are present.

The publish API does not accept repository, commit SHA, tag target, artifacts
or release notes from the request body. These values are loaded from the
immutable candidate record.

## Provider adapter

Add `GitHubAppReleaseProvider`, a least-privilege adapter exposing only:

- `get_tag_ref(repository, tag_name)`
- `create_tag_ref(repository, tag_name, target_commit_sha)`
- `get_release_by_tag(repository, tag_name)`
- `create_release(repository, tag_name, target_commit_sha, name, body, prerelease)`

It may inherit read-only HTTP transport mechanics, but must not expose push,
branch update, PR merge, review dismissal, deployment or workflow mutation.

Tag creation uses GitHub's Git References API with a lightweight tag ref:
`refs/tags/{tag_name}` and `sha={merge_commit_sha}`. The provider then reads
the remote ref back and confirms it points to the exact merge commit. If the
tag already exists at another SHA, publication is permanently blocked for
that version; never move or force-update a release tag.

Release creation uses the GitHub Releases API with the exact tag, release
name, generated release notes and prerelease flag derived from candidate
channel. A stable channel is not prerelease; alpha/beta/rc/dev are prerelease.

## State machine

`approved → publishing → tag_created_release_pending → published`

Failure and recovery states:
- `needs_reconciliation`: a provider request returned an ambiguous result.
- `tag_conflict`: tag exists but points to another commit.
- `release_conflict`: a release exists but does not match the candidate.
- `retry_safe`: read-after-write reconciliation proved no tag/release exists.
- `provider_rejected`: provider rejected a request for a deterministic reason.

State transitions are persisted in the durable tenant state store. The initial
publish operation is create-only and idempotent per candidate. Duplicate
requests return the current operation state and never start an independent
second release operation.

## Idempotency and ambiguous outcomes

The operation key is scoped to tenant + candidate ID. The first request
creates an immutable operation claim before any external side effect.

1. Read the tag ref and release by tag.
2. If a matching release already exists and the tag points to the merge SHA,
   reconcile to `published`.
3. If a tag exists at a different SHA, mark `tag_conflict` and stop.
4. If no tag exists, create it once, then read it back and verify the SHA.
5. Persist `tag_created_release_pending` before creating the release.
6. Create the release, then read the release and tag back.
7. Persist `published` only after both remote objects are verified.

On timeout or connection loss, persist `needs_reconciliation`. The reconcile
endpoint performs read-only provider calls first. It never creates or moves a
tag. If the matching release exists, it records success. If the matching tag
exists but the release is absent, it records `tag_created_release_pending`
and allows an explicit retry of the release-create step. If no remote object
exists, it records `retry_safe`; a human operator may explicitly retry.

A duplicate GitHub release response is not assumed to be success. Read the
release by tag and verify repository, tag, prerelease flag and target SHA.

## Release content

The GitHub Release body should contain:
- product name and version;
- concise user-facing release notes;
- source repository, SoftwareRun ID and PR URL;
- reviewed PR head SHA and merge commit SHA;
- build workflow URL and workflow run ID;
- artifact names, media types, byte sizes and SHA-256 digests;
- SBOM format, digest and download URI;
- compatibility notes, known limitations and support links.

Do not embed signed object-storage URLs or secrets. Prefer stable authenticated
download routes or public immutable release artifact URLs. Artifact bytes are
verified by H2 before approval. GitHub Release attachments are a separate
future capability; H3 initially publishes immutable artifact references.

## Persistence

Store one immutable operation claim and a durable state record in
`software_release_publications` namespace, keyed by candidate ID. Include:
- candidate ID and content fingerprint;
- tenant/project/repository/version/tag;
- merge commit SHA and verification/approval IDs;
- remote tag ref and tag target SHA;
- GitHub release ID, URL and prerelease flag;
- state, safe error code, timestamps and reconciliation observations.

Do not store credentials, signed URLs, raw provider response bodies or
exception strings. Provider response data must be reduced to a documented
allowlist.

## API outline

- `POST /api/admin/release-candidates/{candidate_id}/publish`
  - tenant ID and explicit confirmation only; all release content comes from
    the candidate and H2 approval.
- `GET /api/admin/release-candidates/{candidate_id}/publication?tenant_id=...`
  - tenant-scoped publication state.
- `POST /api/admin/release-candidates/{candidate_id}/publication/reconcile`
  - explicit read-after-write reconciliation; no implicit mutation.

Publishing requires a trusted tenant administrator or platform release
operator according to host RBAC. H2's release_approver is recorded as the
approval actor; the publisher may be a different operator. Production
policies may require a separate `release_publisher` role.

## Tests and failure injection

- Approved candidate with matching tag and release -> idempotent published.
- No tag/release -> create tag, verify SHA, create release, verify both.
- Existing tag at different SHA -> permanent conflict, no overwrite.
- Existing release with wrong tag/target -> conflict.
- Timeout after tag creation -> reconcile to tag_created_release_pending.
- Timeout after release creation -> reconcile to published.
- Duplicate publish request -> one operation, no second tag/release.
- Tenant mismatch or missing approval -> denied before provider call.
- Candidate fingerprint changed -> approval invalid, publish denied.
- Provider credentials remain server-side.
- Test provider call order and assert no write method other than create tag
  and create release is available.

## Implementation sequence

### H3A — Release App Provider
Separate token supplier, minimal GitHub API surface, tag/ref and release reads,
create-only tag and release writes, pagination/error handling and provider
contract tests.

### H3B — Durable Publication Service
Approval and candidate verification preconditions, idempotency claim, tag
verification, release creation, state transitions and sanitized audit data.

### H3C — Reconciliation
Read-after-write recovery, ambiguous timeout tests, tag/release conflict
handling and explicit retry rules.

### H3D — Admin API and Release UI
Publish, inspect, reconcile, audit history and clear separation between
candidate, approved, publishing and published states.

## Acceptance

- A release tag always points to the candidate's exact merge commit.
- A release cannot be published without H2 passed verification and approval.
- Release App cannot merge PRs, push branches, deploy or change workflows.
- No tag is moved or force-updated.
- Ambiguous results are reconciled before retry.
- Duplicate requests do not create duplicate releases.
- Release records are tenant-scoped, immutable in identity and auditable.
- H3 never deploys the released version.
