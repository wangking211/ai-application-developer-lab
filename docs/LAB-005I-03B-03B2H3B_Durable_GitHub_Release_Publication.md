# LAB-005I-03B-03B2H3B — Durable GitHub Release Publication

## Goal

Turn the H3A GitHub Release App Provider into a guarded publication workflow.
Only a tenant-authorized `release_publisher` can publish a candidate that has
a matching H2 verification and independent release approval.

H3B publishes a GitHub Release and immutable Git tag. It does not deploy,
upload binary assets, alter branches, merge pull requests, or move/delete tags.

## Preconditions

- Candidate exists in the requested tenant.
- Candidate has a persisted merge receipt and exact merge commit SHA.
- H2 approval exists and matches the candidate's immutable content fingerprint.
- Caller has `release_publisher` (or platform-admin) authority for the tenant.
- Caller is not the independent release approver.
- Explicit `confirm_publish=true` and a reason are provided.
- Release App provider is configured independently from Read App and Merge App.

## Durable operation and recovery evidence

`SoftwareReleasePublisher` uses two append-only namespaces:

- `software_release_publications`: immutable operation claim, created before
  any remote GitHub write.
- `software_release_publication_events`: immutable phase evidence, keyed by
  operation ID and phase.

The operation identity is deterministic from tenant, candidate ID and approval
fingerprint. Repeating the same request therefore reuses the same operation.
A different candidate revision or approval cannot reuse the operation key.

Events:

1. `tag-verified`: exact tag ref, lightweight commit object type and target SHA.
2. `release-verified`: release ID, tag, URL, draft and prerelease flags.
3. `published`: immutable publication receipt.
4. `tag-conflict` / `release-conflict`: fail-closed evidence when remote state
   conflicts with the approved candidate.

A crash or timeout between remote mutation and local event persistence is safe
to retry: the next request reads the remote GitHub state before attempting any
new create. A 404 is the only absence result; permission and server failures
are not interpreted as absence.

## Git tag policy

- The tag is `v{candidate.version}` and must already match the candidate.
- The target is the exact persisted GitHub merge commit SHA.
- Only lightweight tags whose Git object type is `commit` are accepted.
- If a tag exists and points elsewhere, publication stops. No force update,
  delete, recreate or retarget path exists.
- If a create request times out, the publisher reads the tag again and accepts
  only the exact intended ref/type/SHA.

## GitHub Release policy

- Existing release is read by exact tag.
- A release is accepted only if tag, positive release ID, canonical GitHub URL,
  `draft=false`, and expected prerelease flag match.
- Channels `dev`, `alpha`, `beta`, and `rc` publish as prereleases;
  `stable` publishes as a normal release.
- If creation times out, read by tag before considering another create.
- Existing conflicting release metadata blocks publication; it is never
  updated or deleted.
- Binary asset upload is intentionally excluded; artifact URI and digest remain
  in the approved candidate manifest.

## API

- `POST /api/admin/release-candidates/{candidate_id}/publish`
  - Body: `tenant_id`, `confirm_publish`, `reason`.
  - Requires trusted tenant admin authentication plus `release_publisher`.
- `GET /api/admin/release-publications/{operation_id}?tenant_id=...`
  - Returns the immutable published receipt when complete, otherwise the
    initial operation claim.

Both endpoints return 503 when publisher wiring is absent. Agent Nodes do not
receive the Release App credential or a publish tool.

## Runtime wiring

Runtime creates `SoftwareReleasePublisher` only when both the dedicated
Release App provider and the complete H2 governance adapter set are configured.
It is exposed as `runtime.release_publisher` and
`app.state.software_release_publisher`.

## Tests

```bash
python -m unittest tests.test_software_release_publisher -v
python -m unittest tests.test_software_run_merge_runtime -v
python -m unittest discover -s tests -v
```

Coverage includes successful publish, exact SHA binding, immutable operation
identity, retry without duplicate creates, existing tag conflict, existing
release metadata conflict, stale approval, separation of approver/publisher,
role enforcement, tenant authorization and explicit confirmation.

## Acceptance

- [x] Require matching H2 approval and candidate fingerprint.
- [x] Require a separate release publisher identity and role.
- [x] Persist immutable operation claim before GitHub writes.
- [x] Reconcile remote tag/release after create timeout or conflict.
- [x] Never move or delete an existing tag.
- [x] Verify read-after-write tag and Release metadata.
- [x] Append immutable phase and final publication evidence.
- [x] Tenant-scoped publish and status APIs; fail closed when unconfigured.
- [ ] Live non-production Release App permission and publish test.
- [ ] H3C dedicated reconciliation/status recovery worker and operator actions.
- [ ] H3D release dashboard and operator UX.
