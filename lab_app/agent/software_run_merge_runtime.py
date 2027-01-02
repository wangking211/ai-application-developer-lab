"""Trusted server composition for human-approved SoftwareRun PR merges.

This module is deliberately opt-in. It does not read secrets from environment
variables or request data. The host must inject separate, short-lived GitHub
App installation-token suppliers and its real authentication dependency.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from fastapi import FastAPI

from lab_app.agent.github_app_provider import (
    GitHubAppMergeProvider,
    GitHubAppReadProvider,
    GitHubAppReleaseProvider,
)
from lab_app.agent.github_pr_lifecycle import SoftwareRunPRLifecycle
from lab_app.agent.github_pr_merge import SoftwareRunPRMergeService
from lab_app.agent.github_sync import GitHubPullRequestSyncManager
from lab_app.agent.software_run_delivery_api import install_software_run_delivery_api
from lab_app.agent.software_release import PostgresSoftwareReleaseService
from lab_app.agent.software_release_governance import SoftwareReleaseGovernanceService
from lab_app.agent.software_release_publisher import SoftwareReleasePublisher
from lab_app.agent.software_release_reconciliation import SoftwareReleaseReconciliationService


@dataclass(frozen=True)
class SoftwareRunMergeRuntime:
    read_provider: GitHubAppReadProvider
    merge_provider: GitHubAppMergeProvider
    sync_manager: GitHubPullRequestSyncManager
    pr_lifecycle: SoftwareRunPRLifecycle
    merge_service: SoftwareRunPRMergeService
    release_service: PostgresSoftwareReleaseService
    release_governance_service: SoftwareReleaseGovernanceService | None
    release_provider: GitHubAppReleaseProvider | None
    release_publisher: SoftwareReleasePublisher | None
    release_reconciliation_service: SoftwareReleaseReconciliationService | None


def install_software_run_merge_runtime(
    app: FastAPI, *,
    delivery,
    state_store,
    read_installation_token_provider: Callable[[], str],
    merge_installation_token_provider: Callable[[], str],
    admin_authorizer,
    release_installation_token_provider: Callable[[], str] | None = None,
    remediation_service=None,
    required_statuses_resolver=None,
    artifact_verifier=None,
    sbom_validator=None,
    release_policy_evaluator=None,
    prefix: str = "/api",
) -> SoftwareRunMergeRuntime:
    """Build and mount the complete PR lifecycle + human merge API.

    The two token providers must be distinct callables backed by separately
    permissioned GitHub App installations. The read installation is read-only;
    the merge installation has only Pull requests: write for approved repos.
    Neither credential is exposed to Agent Nodes.
    """
    if not callable(read_installation_token_provider):
        raise ValueError("read_installation_token_provider is required")
    if not callable(merge_installation_token_provider):
        raise ValueError("merge_installation_token_provider is required")
    if read_installation_token_provider is merge_installation_token_provider:
        raise ValueError("read and merge token providers must be separate callables")
    if release_installation_token_provider is not None:
        if not callable(release_installation_token_provider):
            raise ValueError("release_installation_token_provider must be callable")
        if release_installation_token_provider in (
                read_installation_token_provider, merge_installation_token_provider):
            raise ValueError("read, merge and release token providers must be separate callables")
    if not callable(admin_authorizer):
        raise ValueError("host admin_authorizer dependency is required")
    if not callable(getattr(delivery, "get_integration", None)):
        raise ValueError("SoftwareRun delivery service is required")
    if not callable(getattr(state_store, "put", None)):
        raise ValueError("durable tenant state store is required")
    if not callable(getattr(state_store, "claim_once", None)):
        raise ValueError("atomic state-store claim_once support is required")
    if not callable(getattr(getattr(delivery, "store", None), "_connect", None)):
        raise ValueError("PostgreSQL-backed SoftwareRun delivery store is required")

    read_provider = GitHubAppReadProvider(
        installation_token_provider=read_installation_token_provider)
    # This provider has one write method only: the guarded GitHub PR merge.
    merge_provider = GitHubAppMergeProvider(
        installation_token_provider=merge_installation_token_provider)
    release_provider = (
        GitHubAppReleaseProvider(
            installation_token_provider=release_installation_token_provider)
        if release_installation_token_provider is not None else None
    )
    sync_manager = GitHubPullRequestSyncManager(
        provider=read_provider, state_store=state_store)
    pr_lifecycle = SoftwareRunPRLifecycle(
        delivery=delivery, sync_manager=sync_manager, state_store=state_store,
        required_statuses_resolver=required_statuses_resolver)
    merge_service = SoftwareRunPRMergeService(
        delivery=delivery, pr_lifecycle=pr_lifecycle,
        state_store=state_store, merge_provider=merge_provider,
        read_provider=read_provider)
    release_service = PostgresSoftwareReleaseService(
        delivery=delivery, state_store=state_store, build_provider=read_provider)
    governance_adapters = (artifact_verifier, sbom_validator, release_policy_evaluator)
    if any(item is not None for item in governance_adapters) and not all(
            callable(getattr(adapter, method, None)) for adapter, method in (
                (artifact_verifier, "verify"),
                (sbom_validator, "validate"),
                (release_policy_evaluator, "evaluate"))):
        raise ValueError("artifact_verifier, sbom_validator and release_policy_evaluator must be configured together")
    release_governance_service = None
    if all(item is not None for item in governance_adapters):
        release_governance_service = SoftwareReleaseGovernanceService(
            candidate_service=release_service, state_store=state_store,
            artifact_verifier=artifact_verifier,
            sbom_validator=sbom_validator,
            policy_evaluator=release_policy_evaluator)

    release_publisher = None
    if release_provider is not None and release_governance_service is not None:
        release_publisher = SoftwareReleasePublisher(
            candidate_service=release_service,
            governance_service=release_governance_service,
            state_store=state_store,
            release_provider=release_provider)

    release_reconciliation_service = None
    if release_publisher is not None and release_provider is not None:
        release_reconciliation_service = SoftwareReleaseReconciliationService(
            publisher=release_publisher, state_store=state_store,
            release_provider=release_provider)

    install_software_run_delivery_api(
        app, delivery=delivery, admin_authorizer=admin_authorizer,
        pr_lifecycle=pr_lifecycle, remediation_service=remediation_service,
        merge_service=merge_service, release_service=release_service,
        release_governance_service=release_governance_service,
        release_publisher=release_publisher,
        release_reconciliation_service=release_reconciliation_service,
        prefix=prefix)
    runtime = SoftwareRunMergeRuntime(
        read_provider=read_provider, merge_provider=merge_provider,
        sync_manager=sync_manager, pr_lifecycle=pr_lifecycle,
        merge_service=merge_service, release_service=release_service,
        release_governance_service=release_governance_service,
        release_provider=release_provider,
        release_publisher=release_publisher,
        release_reconciliation_service=release_reconciliation_service)
    app.state.software_run_merge_runtime = runtime
    app.state.software_release_service = release_service
    app.state.software_release_governance_service = release_governance_service
    app.state.github_app_release_provider = release_provider
    app.state.software_release_publisher = release_publisher
    app.state.software_release_reconciliation_service = release_reconciliation_service
    return runtime
