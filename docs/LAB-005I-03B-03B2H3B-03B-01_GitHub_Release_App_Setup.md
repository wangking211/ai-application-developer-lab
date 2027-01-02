# H3B-03B-01 — Dedicated GitHub Release App Configuration

## Status

This document defines the operator setup for a dedicated non-production GitHub
Release App. It does not create an App, install it, generate credentials, or
publish a release.

The currently connected GitHub installation visible to the development
connector is the ChatGPT Codex Connector. It is not evidence that a dedicated
Release App exists. Do not reuse its credentials or broaden its installation
for this release service.

## 1. Isolation model

Create a dedicated GitHub App named, for example,
`LAB-005 Release Acceptance`.

Create a disposable private test repository under the account or organization
that will own the App, for example `lab005-release-acceptance`.

Install this App on **only** that repository. Do not install it on all
repositories. Do not use a production or customer repository.

Keep the App separate from:
- the ChatGPT Codex Connector installation;
- any production GitHub App used by other products;
- developer personal access tokens;
- Actions workflow tokens used by CI.

## 2. App permissions

For the current Tag + Release publication scope, configure:

| Permission | Access | Reason |
|---|---|---|
| Metadata | Read-only (implicit) | Repository identity |
| Contents | Read and write | Create a lightweight Tag ref and Release |
| All other repository permissions | No access | Not required for Tag + Release |

Do not grant Administration, Actions, Workflows, Pull requests, Checks,
Deployments, Secrets, Packages, Issues, or organization permissions to this
publisher App.

If a future acceptance step needs to read PR approvals, checks, or workflow
provenance, use a separate read-only App/installation or a separate narrowly
scoped read-only provider. Do not expand the write-capable publisher App merely
for convenience.

## 3. Installation constraints

- Select **Only select repositories**.
- Select only `lab005-release-acceptance`.
- Record App ID and Installation ID in the secret manager, not in Git.
- Record the owner/repository allowlist in trusted server configuration.
- Reject any publish request whose repository is not in the allowlist.
- Do not expose the App private key or installation token to an Agent, browser,
  task payload, database row, candidate metadata, log, or release note.

The installation must be reviewed in GitHub Settings → Applications →
Installed GitHub Apps before any live test.

## 4. Credential handling

Required trusted runtime inputs:

| Input | Handling |
|---|---|
| `GITHUB_RELEASE_APP_ID` | Secret-manager value; numeric identifier |
| `GITHUB_RELEASE_INSTALLATION_ID` | Secret-manager value; numeric identifier |
| `GITHUB_RELEASE_PRIVATE_KEY_PEM` | Secret-manager secret; never a repository file |
| `GITHUB_RELEASE_ALLOWED_REPOSITORIES` | Trusted allowlist; exact owner/name values |
| `GITHUB_RELEASE_API_TIMEOUT_SECONDS` | Non-secret setting; bounded to 1–60 |

The current `GitHubAppReleaseProvider` accepts an
`installation_token_provider` callable. A trusted server bootstrap must:
1. load the App ID and private key from the secret manager;
2. create a short-lived App JWT in memory;
3. exchange it for an installation access token for the configured
   Installation ID;
4. verify the installation token is scoped to the expected installation;
5. return the short-lived token to the provider on demand;
6. refresh before expiry without logging the token.

Never commit a real `.env`, PEM, JWT, or installation token. Never place
credentials in workflow YAML, command-line arguments, Agent prompts, test
fixtures, or screenshots.

### Implemented repository allowlist adapter

The branch now includes `AllowlistedGitHubAppReleaseProvider`. It requires a
non-empty trusted set of exact `owner/name` repositories, rejects an
out-of-scope repository before any HTTP request, and retains only the
Tag/Release read/create surface. Unit tests cover empty/malformed allowlists,
out-of-scope rejection, allowed Tag reads, and the absence of unsupported
mutation methods.

This adapter is a defense-in-depth boundary. It does not prove that the
GitHub App installation itself is restricted to one repository; the operator
must still verify the installation selection in GitHub Settings.

## 5. Runtime safeguards required before live E2E

The publisher bootstrap must fail closed unless all of the following are true:

- App ID and Installation ID are present and parse as positive integers.
- Private key is loaded from the approved secret manager.
- Installation ID belongs to the configured App.
- Installation repository selection is restricted to the single test repo.
- The requested owner/name is an exact member of the trusted allowlist.
- Provider API host is exactly `https://api.github.com`.
- Network timeout is finite and within the provider's configured bound.
- The installation token is short-lived and never persisted.
- Only Tag + Release create/read operations are exposed; no Tag update/delete,
  branch push, PR merge, asset upload, Actions write, or deployment method is
  available through this publisher.

The current provider class accepts an injected token supplier and transport.
That is an extension point, not a complete credential bootstrap. Do not claim
the App is production-ready until the trusted JWT → installation-token
bootstrap and installation/repository allowlist checks are implemented and
tested.

## 6. Setup verification checklist

Before creating the first candidate:

- [ ] Dedicated App created.
- [ ] App permissions match Section 2.
- [ ] App installed on only the dedicated test repository.
- [ ] App ID and Installation ID stored in secret manager.
- [ ] Private key stored in secret manager and access restricted to publisher runtime.
- [ ] Trusted bootstrap exchanges JWT for installation token.
- [ ] Token refresh and expiry behavior tested without printing token material.
- [ ] Repository allowlist rejects any other repository.
- [ ] Negative permission tests confirm no unsupported write API is callable.
- [ ] Audit log records App/installation identifiers and repository name, never secrets.
- [ ] Operator and independent reviewer approve the environment.

## 7. Safe first live test

Use a synthetic candidate and an existing known commit in the dedicated test
repository. Use a unique version such as
`0.0.0-lab005-acceptance-<run-id>`. No binary assets.

The first live test is permitted only after H3B-03A CI is green on the exact
PR head and every item in Section 6 is checked. Then create and verify a
lightweight Tag and GitHub Release, perform an idempotent retry, and preserve
the evidence described in the H3B acceptance runbook.

Do not test cleanup by moving or deleting a Tag. Keep the test Release as
auditable evidence.

## 8. Current acceptance state

| Item | State |
|---|---|
| Dedicated Release App exists | Not verified |
| Dedicated test repository exists | Not verified |
| App restricted to one test repository | Not verified |
| Trusted JWT/token bootstrap | Not yet verified in this branch |
| Runtime repository allowlist | Implemented in `AllowlistedGitHubAppReleaseProvider`; bootstrap wiring and runtime test pending |
| CI green on exact PR head | Not verified |
| Live Tag + Release E2E | Not run |

The PR must remain Draft until the above items are completed and independently
reviewed.
