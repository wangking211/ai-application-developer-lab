# LAB-005I-03B-03B2H3A — GitHub Release App Provider

## Scope

Implement the least-privilege GitHub provider used by H3 publication services.
This increment implements the provider contract only. It does not create an
end-to-end publication operation, persist publication state, expose publish
HTTP routes, or automatically write to a repository.

## Provider

`GitHubAppReleaseProvider` is implemented in
`lab_app/agent/github_app_provider.py`.

It is configured with a dedicated `release_installation_token_provider`
callable. Runtime composition accepts this supplier separately from the
Read App and Merge App suppliers. Existing installations remain compatible:
the release supplier is optional until H3B is installed.

The provider offers exactly two write operations:

- `create_tag_ref(repository, tag_name, target_commit_sha)`
- `create_release(repository, tag_name, target_commit_sha, name, body, prerelease)`

Read operations:

- `get_tag_ref(repository, tag_name)`
- `get_release_by_tag(repository, tag_name)`

It does not expose write methods for branch pushes, PR merge, reviews,
workflow dispatch, deployments, tag updates or deletion.

## GitHub REST operations

### Read tag

`GET /repos/{owner}/{repo}/git/ref/tags/{tag}`

Returns a sanitized snapshot containing ref, object type, object SHA and URL.
A 404 maps to `None`; all other API errors remain errors.

### Create lightweight tag

`POST /repos/{owner}/{repo}/git/refs`

Body:

```json
{
  "ref": "refs/tags/v1.2.3",
  "sha": "<full lowercase merge commit SHA>"
}
```

The provider accepts only a safe version-like tag name and a full lowercase
40-character commit SHA. It requires GitHub to return the exact requested ref,
object type `commit`, and exact target SHA. Annotated tags are not created by
this operation.

### Read release

`GET /repos/{owner}/{repo}/releases/tags/{tag}`

A 404 maps to `None`. The response is reduced to an allowlisted snapshot:
release ID, tag, name, URL, draft, prerelease and target_commitish.

### Create release

`POST /repos/{owner}/{repo}/releases`

The provider sends the exact tag, merge SHA as target_commitish, release name,
body, `draft=false`, and the explicit prerelease flag. It requires a positive
release ID, exact tag, non-draft status, matching prerelease flag and a
canonical GitHub release URL in the response.

The provider does not upload binary assets. H3 initially publishes immutable
artifact references already verified and approved by H2.

## Input and response safety

- Repository is validated as a safe owner/name identifier.
- Tag names reject path separators, traversal, invalid Git ref patterns,
  trailing dots and `.lock` suffixes.
- Target SHA must be exactly 40 lowercase hexadecimal characters.
- Release name is limited to 200 characters; body to 125,000 characters.
- `prerelease` must be a strict boolean.
- Only documented response fields are returned to callers.
- GitHub error messages are truncated by the shared provider and tokens are
  never included in exceptions.
- A 404 is treated as absence only for the two explicit read-by-identity
  methods; permission, validation, rate-limit and server errors propagate.

## Runtime wiring

`install_software_run_merge_runtime(...)` accepts:

- `read_installation_token_provider`
- `merge_installation_token_provider`
- `release_installation_token_provider` (optional)

When provided, all three must be distinct callable objects. Runtime exposes
`release_provider` and `app.state.github_app_release_provider`. The provider
is not available to Agent Nodes and no publishing route is mounted in H3A.

GitHub App permission design:

- Read App: repository/PR/checks/actions read as required by H1/H2.
- Merge App: Pull requests: write only.
- Release App: Contents: write and Metadata: read, installed only on
  allowlisted repositories. Do not grant Actions, Pull requests, Deployments
  or Administration write permissions.

## Tests

```bash
python -m unittest tests.test_github_app_provider -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest discover -s tests -v
```

Contract tests cover tag creation, release creation, exact SHA binding,
release prerelease metadata, read-after-write snapshots, 404 handling,
malformed provider responses, invalid inputs, separate token suppliers and
backward-compatible runtime installation without a Release App.

## Acceptance

- [x] Separate Release App token supplier.
- [x] Runtime rejects shared Read/Merge/Release token suppliers.
- [x] Read tag and release by exact tag identity.
- [x] Create lightweight tag pointing to an exact commit SHA.
- [x] Create non-draft GitHub Release with explicit prerelease flag.
- [x] Validate provider responses and sanitize returned fields.
- [x] Missing tag/release is represented as `None`.
- [x] No update/delete/push/merge/deploy methods on Release Provider.
- [x] Existing runtime setup remains compatible when Release App is not configured.
- [ ] Live non-production GitHub App installation permission test — environment
      setup required; do not use the production Release App for this test.
- [ ] H3B publication orchestration and durable operation state.
