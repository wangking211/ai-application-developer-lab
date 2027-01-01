# LAB-005I-03B-03B2G — Runtime wiring and production activation

## What was missing

The merge service, provider and routes existed, but the host application had no
single opt-in composition function connecting them. A green service-unit-test
run therefore did not prove the routes were mounted in the real application.

This increment adds `install_software_run_merge_runtime` in
`lab_app.agent.software_run_merge_runtime`. The host explicitly injects the
existing SoftwareRun delivery service, durable state store, two token
suppliers and its real admin authentication dependency.

## Host integration

Call this once during trusted server bootstrap, after constructing the
PostgreSQL-backed `PostgresSoftwareRunDelivery` and its durable
`PostgresStateStore`:

```python
from lab_app.agent.software_run_merge_runtime import (
    install_software_run_merge_runtime,
)

runtime = install_software_run_merge_runtime(
    app,
    delivery=software_run_delivery,
    state_store=postgres_state_store,
    read_installation_token_provider=github_read_token_supplier,
    merge_installation_token_provider=github_merge_token_supplier,
    admin_authorizer=real_admin_auth_dependency,
    required_statuses_resolver=required_statuses_for_repo,
)
```

Do not use `lab_app.api:app` for this: it is explicitly a local teaching demo.
The production host must use its own real identity provider and PostgreSQL
connections. Do not place credentials in source, request bodies, task payloads,
or Agent Node configuration.

## GitHub App split

Create two separately permissioned GitHub App installations or independently
scoped installation-token issuers:

| Provider | Minimum permissions | Purpose |
|---|---|---|
| Read App | Pull requests: read; Checks: read; Commit statuses: read; Actions: read; Administration: read only if required to read branch protection | PR, review, thread, CI and protection evidence |
| Merge App | Pull requests: write only | The single guarded PR merge endpoint |

The runtime rejects the same callable object for both token suppliers. The
deployment must additionally verify that the suppliers issue tokens for
separately permissioned installations and repository allowlists. Never grant
Contents: write, Actions: write, deployments or administration write to the
Merge App. Keep private keys in a managed secret store and mint short-lived
installation tokens on demand.

## Host authorization

The injected `admin_authorizer` must authenticate the user and return a
trusted principal dictionary. The route enforces tenant access. The merge
service additionally requires `merge_approver` (or platform administrator),
and rejects the SoftwareRun requester and the independent code reviewer.
Do not trust role or tenant fields supplied in the JSON request.

## Corrected persisted identity

The SoftwareRun integration lookup now includes the immutable requester ID
from `software_runs`. Merge approval cannot proceed if requester identity is
missing. The publication receipt is also checked against the persisted
repository, branch, base branch and commit SHA before merge.

## Endpoints

- `GET /api/admin/software-runs/{run_id}/delivery`
- `POST /api/admin/software-runs/{run_id}/delivery/pr-sync`
- `GET /api/admin/software-runs/{run_id}/delivery/pr-status`
- `POST /api/admin/software-runs/{run_id}/delivery/merge`
- `POST /api/admin/software-runs/{run_id}/delivery/merge/{merge_id}/reconcile`

All require the host authentication dependency and tenant authorization.
Merge additionally requires a separate `merge_approver` role.

## Activation checklist

- [ ] Host uses PostgreSQL-backed SoftwareRun delivery and durable state store.
- [ ] Real authentication dependency validates signature, issuer, audience,
      expiry and account/tenant status.
- [ ] Read and Merge GitHub Apps are installed only on approved repositories.
- [ ] Read and Merge installation tokens are independently permissioned.
- [ ] GitHub branch protection and required checks are enabled on target branch.
- [ ] Required status names are configured via trusted server-side resolver.
- [ ] Merge approver identity is distinct from requester and code reviewer.
- [ ] Webhook ingress is signature-verified and mapped to tenant/repository.
- [ ] A non-production test repository is used for the first real PR merge test.
- [ ] Production merge remains disabled until the non-production acceptance
      evidence is reviewed.

## Verification

Run:

```bash
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest tests.test_pr_merge_service -v
python -m unittest tests.test_github_app_provider -v
python -m unittest discover -s tests -v
```

A successful CI run verifies composition, authorization gates, provider
request shape and unit/integration test contracts. It does not verify that
real GitHub App credentials or repository branch protection have been
configured. The first live test must be performed in a dedicated non-production
repository with an authorized human operator.
