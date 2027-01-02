# LAB-005I H3B-03A / 03B — Release Publication Acceptance Runbook

## 1. Scope

This runbook defines the release-publication acceptance gate and the controlled
non-production GitHub Release App test. It does not authorize a production
release, merge a PR, move/delete a Tag, or deploy software.

## 2. H3B-03A automated gate

The `.github/workflows/python-tests.yml` workflow contains the focused
`release-publication-hardening` job. It provisions PostgreSQL 16 and runs:

```bash
python -m unittest discover -s tests -p 'test_software_release_publisher.py' -v
python -m unittest discover -s tests -p 'test_state_store.py' -v
LAB_TEST_POSTGRES_DSN='postgresql://lab:<password>@localhost:5432/lab_test' \
  python -m unittest discover -s tests -p 'test_postgres_webhook_queue.py' -v
```

The workflow exposes `workflow_dispatch`. GitHub requires a manually
dispatched workflow file to exist on the repository's default branch before
the manual trigger is available. Since this workflow change is currently on
the feature branch, do not assume it can be manually dispatched before the
workflow file reaches the default branch.

Before merge, the expected trigger is the PR's `pull_request` event targeting
`main`. Confirm Actions is enabled for the repository and inspect the PR
Checks tab for the `Release publication hardening (SQLite + PostgreSQL)`
job. If no run is created, investigate repository Actions settings and workflow
event/branch filters; do not treat an empty run list as a pass.

After the workflow file exists on the default branch, maintainers can select
`Python tests` in GitHub Actions, choose the exact feature branch, and run
`workflow_dispatch`.

The job must finish green on the exact PR head SHA. A run on an earlier commit
does not validate later changes. Record the workflow URL, head SHA, conclusion,
and test summary in the PR before considering merge.

## 3. Dedicated non-production GitHub test environment
Before creating the App, follow
`docs/LAB-005I-03B-03B2H3B-03B-01_GitHub_Release_App_Setup.md` for the exact
permission and credential boundary. The runtime must use
`AllowlistedGitHubAppReleaseProvider` with an operator-configured exact
repository allowlist; this does not replace verifying the App installation's
own selected-repository restriction in GitHub Settings.


Create or designate a disposable GitHub repository, for example
`<organization>/lab005-release-acceptance`. Do not use a customer repository
or a repository containing production release assets.

### GitHub App installation

- Create a dedicated GitHub App for this acceptance environment.
- Install it on only the designated test repository.
- Grant only repository Metadata: Read and Contents: Read & write.
- Do not grant Administration, Actions, Pull requests, Workflows, Deployments,
  Secrets, or organization-wide repository access.
- Keep the App private key in the trusted secret manager/runtime bootstrap.
- Generate short-lived installation tokens server-side. Never send private keys
  or tokens to an Agent, browser, test candidate, repository file, or log.

### Test repository fixture

- Use a known existing commit in the test repository as the target SHA.
- Use a unique version/tag per acceptance run (for example
  `0.0.0-lab005-acceptance-<run-id>`) to avoid collisions.
- Use synthetic release notes and no binary assets.
- Do not reuse a production tag or version.
- Keep the test repository after acceptance for audit; do not add tag deletion
  or tag movement to the publisher to clean up.

## 4. Acceptance sequence

1. Confirm the PR head SHA has a green H3B-03A job.
2. Confirm the GitHub App installation is restricted to the test repository.
3. Create a test Release Candidate referencing the fixture commit and record
   its immutable content fingerprint.
4. Run H2 verification and require a `passed` result bound to the exact
   tenant, candidate ID and fingerprint.
5. Approve the candidate with a reviewer identity different from the publisher.
6. Publish using an authorized `release_publisher` identity and explicit
   confirmation.
7. Independently read the Tag and Release from GitHub and compare:
   - exact `refs/tags/<tag>` ref;
   - lightweight commit object type;
   - object SHA equals the approved commit SHA;
   - Release tag name, positive Release ID, canonical HTTPS URL and prerelease
     metadata;
   - tenant/candidate/fingerprint/approval/verification evidence.
8. Repeat the publish request and confirm no duplicate Tag or Release is made.
9. Simulate a provider timeout in the Fake Provider suite and confirm
   `needs_reconciliation`; run the read-only reconciliation flow and confirm
   the remote state is classified without mutation.
10. Preserve the workflow URL, run ID, PR head SHA, candidate ID, verification
    ID, approval ID, operation ID, Tag, Release URL and audit evidence.

## 5. Negative acceptance cases

The test must also verify that:
- wrong tenant, missing role, malformed principal, same approver/publisher,
  failed/stale verification and missing explicit confirmation are rejected;
- an existing Tag pointing to another commit is never moved;
- a lost create response is reconciled by reading remote state before retry;
- a changed Tag after Release creation blocks success;
- a non-canonical or lookalike Release URL is rejected;
- a lease held by another worker blocks publication;
- a stale owner cannot renew or release a successor's lease;
- a 429/5xx/transport failure is marked for reconciliation and raw provider
  error text is not persisted.

## 6. Stop conditions

Stop acceptance and do not retry a write if:
- the App installation repository or permissions are broader than specified;
- the target SHA, candidate fingerprint, verification, approval or tenant does
  not match exactly;
- remote Tag/Release metadata conflicts with the approved candidate;
- lease renewal fails;
- GitHub returns an ambiguous write result and read-after-write cannot
  establish the exact remote state;
- the workflow did not run on the current PR head SHA.

## 7. Evidence and sign-off

Acceptance record:

| Field | Value |
|---|---|
| PR URL / head SHA | Pending |
| H3B-03A workflow URL / conclusion | Pending |
| Test repository | Pending |
| GitHub App installation ID | Store securely; do not put secrets here |
| Candidate / verification / approval IDs | Pending |
| Publisher identity | Pending |
| Publication operation ID | Pending |
| Tag / Release URL | Pending |
| Negative tests | Pending |
| Reviewer / acceptance date | Pending |

The PR remains draft and must not be merged until the focused CI job is green,
the controlled non-production E2E has passed, and an independent reviewer has
approved the implementation.
