# LAB-005I-03B-03B2D — Git Provider and reviewed PR publication

## Objective

Publish only independently reviewed SoftwareRun changes to a deterministic
provider branch and a draft Pull Request. The publication action does not merge,
deploy or release production artifacts.

## Provider boundary

- GitProvider is the provider-neutral contract.
- GitHubGitProvider is the first adapter and uses GitHub's Git Database REST API.
- Credentials are resolved per tenant/repository at request time. Tokens are
  never stored in SoftwareRun, publication rows, PR bodies or logs.
- Repository identity comes from a trusted tenant-scoped registry. Arbitrary
  remote URLs and caller-supplied GitHub hosts are not accepted.
- GitLab can implement the same contract in a later adapter.

## Publication flow

1. The SoftwareRun must have a passed sandbox quality gate and an independent
   review decision of approved.
2. The integration worktree remains retained after review approval.
3. WorkspaceManager.export_publication_changes verifies workspace ownership,
   immutable base commit, no HEAD drift, safe regular files, UTF-8 content,
   bounded file count and byte size. Binary files, symlinks, hardlinks,
   protected metadata and secret paths are rejected.
4. GitHubGitProvider verifies the target branch still points at the approved
   base SHA. If the branch moved, publication is blocked pending rebase and
   renewed review.
5. The adapter creates Git blobs, a tree based on the approved base tree, a
   commit whose sole parent is the approved base commit, a deterministic
   publication branch, and a draft Pull Request.
6. SoftwareRun stores the provider receipt, commit SHA, branch and PR URL.
7. The integration worktree may be released only after the PR is opened or
   the delivery is rejected.

## API

POST /api/admin/software-runs/{run_id}/delivery/publish

Body:
{"tenant_id":"..."}

The endpoint must be mounted with the host application's trusted
admin_authorizer. The delivery service must be constructed with a trusted
GitProvider and a WorkspaceManager that can verify/export the integration
worktree. The provider's token resolver must use a least-privilege GitHub App
installation token or fine-grained token scoped to the target repository.

## Durable states

- approved_for_publish: human review approved; worktree retained.
- publishing: durable intent created before provider calls.
- pull_request_open: commit and draft PR receipt persisted.
- needs_reconciliation: provider operation ended ambiguously. Do not blindly
  retry; inspect the deterministic branch, commit marker, PR and DB receipt.

The branch name is deterministic per SoftwareRun. The adapter can recover an
existing branch only if its commit marker and sole parent match the same run
and approved base. It can recover an already-open PR by head/base branch.

## Explicit non-goals

- No automatic PR merge.
- No deployment or production release.
- No approval by the author or executing Agent.
- No arbitrary shell execution or git push from Agent Nodes.
- No automatic rebase after target branch drift.
- No broad repository token or cross-tenant repository access.

## Follow-on

LAB-005I-03B-03B2E should add PR webhook/CI status reconciliation, required
status checks, reviewer feedback ingestion, requested-changes remediation,
and a separate human-authorized merge/release workflow.
