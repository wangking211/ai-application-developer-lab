"""Trusted PR webhook handler factory.

The expected reviewed head SHA is resolved from the application's approved
ChangeManifest store, never copied from the webhook payload. The sync manager
then compares the live GitHub PR head against that reviewed SHA.
"""
from __future__ import annotations


def create_pull_request_sync_handler(*, sync_manager, expected_head_sha_resolver):
    if not callable(expected_head_sha_resolver):
        raise ValueError("expected_head_sha_resolver must be callable")
    if not callable(getattr(sync_manager, "sync", None)):
        raise ValueError("sync_manager must provide sync()")

    def handle(event: dict) -> dict:
        if not isinstance(event, dict):
            raise ValueError("webhook event must be an object")
        if event.get("event_name") != "pull_request":
            raise ValueError("handler only accepts pull_request events")
        tenant_id = event.get("tenant_id")
        repository = event.get("repository")
        pr_number = event.get("pr_number")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise PermissionError("verified tenant mapping is required")
        if not isinstance(repository, str) or not repository.strip():
            raise ValueError("repository is required")
        if not isinstance(pr_number, int) or pr_number < 1:
            raise ValueError("PR number is required")
        expected_sha = expected_head_sha_resolver(
            tenant_id=tenant_id, repository=repository, pr_number=pr_number)
        if not isinstance(expected_sha, str) or len(expected_sha) != 40:
            # Keep the event retryable until the approved manifest is available.
            raise RuntimeError("approved manifest head SHA is not available")
        return sync_manager.sync(
            tenant_id=tenant_id, repository=repository,
            pr_number=pr_number, expected_head_sha=expected_sha)

    return handle
