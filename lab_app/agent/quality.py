"""LAB-005E: evidence-based quality gates and bounded repair planning.

This module analyzes test evidence and creates reviewable repair proposals.
It does not execute shell commands, modify source files, approve changes, or merge.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from typing import Any
import uuid


MAX_REPORT_BYTES = 2 * 1024 * 1024
MAX_TESTCASES = 10000
MAX_FAILURE_TEXT = 4000
MAX_REPAIR_ATTEMPTS = 5


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bounded_text(value: str | None, limit: int = MAX_FAILURE_TEXT) -> str:
    if not value:
        return ""
    return value[:limit]


def _safe_xml_root(xml_text: str) -> ET.Element:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise ValueError("XML report is required")
    raw = xml_text.encode("utf-8")
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("XML report exceeds size limit")
    # Reports are untrusted artifacts. Reject DTD/entity declarations before parsing.
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", xml_text, flags=re.IGNORECASE):
        raise ValueError("DTD and entity declarations are not allowed")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("invalid XML report") from exc


@dataclass(frozen=True)
class TestCaseEvidence:
    classname: str
    name: str
    status: str
    duration_seconds: float | None = None
    message: str = ""
    details: str = ""


@dataclass(frozen=True)
class QualityThresholds:
    min_pass_rate: float = 1.0
    min_line_coverage: float | None = None
    max_failures: int = 0
    max_errors: int = 0
    max_skipped: int | None = None

    def validate(self) -> None:
        if not 0 <= self.min_pass_rate <= 1:
            raise ValueError("min_pass_rate must be between 0 and 1")
        if self.min_line_coverage is not None and not 0 <= self.min_line_coverage <= 1:
            raise ValueError("min_line_coverage must be between 0 and 1")
        if self.max_failures < 0 or self.max_errors < 0:
            raise ValueError("failure and error thresholds cannot be negative")
        if self.max_skipped is not None and self.max_skipped < 0:
            raise ValueError("max_skipped cannot be negative")


@dataclass
class QualityEvidence:
    evidence_id: str
    tenant_id: str
    workspace_id: str
    test_run_id: str
    repair_cycle_id: str
    created_at: str
    report_sha256: str
    coverage_report_sha256: str | None
    total: int
    passed: int
    failures: int
    errors: int
    skipped: int
    pass_rate: float
    line_coverage: float | None
    cases: list[dict]
    diagnostics: list[dict]
    gate_status: str = "pending"
    gate_reasons: list[str] = field(default_factory=list)


@dataclass
class RepairProposal:
    proposal_id: str
    tenant_id: str
    workspace_id: str
    evidence_id: str
    attempt_number: int
    max_attempts: int
    status: str
    title: str
    instructions: str
    affected_tests: list[str]
    diagnostics: list[dict]
    created_at: str
    source_report_sha256: str


def parse_junit_report(xml_text: str) -> list[TestCaseEvidence]:
    root = _safe_xml_root(xml_text)
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError("expected JUnit testsuite or testsuites root")
    nodes = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases: list[TestCaseEvidence] = []
    for suite in nodes:
        for node in suite.findall("testcase"):
            if len(cases) >= MAX_TESTCASES:
                raise ValueError("JUnit testcase count exceeds limit")
            status = "passed"
            message = ""
            details = ""
            for child in list(node):
                if child.tag in ("failure", "error"):
                    status = "failure" if child.tag == "failure" else "error"
                    message = _bounded_text(child.attrib.get("message"))
                    details = _bounded_text(child.text)
                    break
                if child.tag == "skipped":
                    status = "skipped"
                    message = _bounded_text(child.attrib.get("message"))
            duration = None
            try:
                if node.attrib.get("time") is not None:
                    duration = float(node.attrib["time"])
                    if duration < 0:
                        duration = None
            except (TypeError, ValueError):
                duration = None
            cases.append(TestCaseEvidence(
                classname=_bounded_text(node.attrib.get("classname"), 512),
                name=_bounded_text(node.attrib.get("name"), 512),
                status=status,
                duration_seconds=duration,
                message=message,
                details=details,
            ))
    if not cases:
        raise ValueError("JUnit report contains no testcases")
    return cases


def parse_coverage_xml(xml_text: str) -> float:
    root = _safe_xml_root(xml_text)
    if root.tag != "coverage":
        raise ValueError("expected Cobertura coverage root")
    try:
        covered = float(root.attrib["lines-covered"])
        valid = float(root.attrib["lines-valid"])
    except (KeyError, ValueError) as exc:
        raise ValueError("coverage report is missing line metrics") from exc
    if valid <= 0 or covered < 0 or covered > valid:
        raise ValueError("coverage line metrics are invalid")
    return covered / valid


def classify_failures(cases: list[TestCaseEvidence]) -> list[dict]:
    diagnostics = []
    for case in cases:
        if case.status not in ("failure", "error"):
            continue
        combined = (case.message + "\n" + case.details).lower()
        if any(x in combined for x in ("assert", "expected", "actual")):
            category = "assertion_or_behavior"
            recommendation = "Compare expected and actual behavior; inspect the implementation and test contract."
        elif any(x in combined for x in ("importerror", "modulenotfounderror", "no module named")):
            category = "dependency_or_import"
            recommendation = "Check declared dependencies, package boundaries, and import paths."
        elif any(x in combined for x in ("timeout", "timed out", "deadline")):
            category = "timeout_or_performance"
            recommendation = "Inspect blocking operations, resource use, and timeout assumptions."
        elif any(x in combined for x in ("permission", "forbidden", "unauthorized")):
            category = "authorization_or_permissions"
            recommendation = "Review role, tenant, and resource authorization; do not weaken access controls to pass tests."
        elif any(x in combined for x in ("connection", "network", "dns", "refused")):
            category = "environment_or_service_dependency"
            recommendation = "Check whether the test should use a deterministic fixture or an explicitly provisioned service."
        else:
            category = "unclassified"
            recommendation = "Inspect the bounded failure details and reproduce in the approved test profile."
        diagnostics.append({
            "test_id": f"{case.classname}.{case.name}".strip("."),
            "category": category,
            "message": case.message,
            "details": case.details,
            "recommendation": recommendation,
        })
    return diagnostics


def evaluate_quality_gate(evidence: QualityEvidence,
                          thresholds: QualityThresholds) -> QualityEvidence:
    thresholds.validate()
    reasons = []
    if evidence.failures > thresholds.max_failures:
        reasons.append(f"failures {evidence.failures} exceed {thresholds.max_failures}")
    if evidence.errors > thresholds.max_errors:
        reasons.append(f"errors {evidence.errors} exceed {thresholds.max_errors}")
    if evidence.pass_rate < thresholds.min_pass_rate:
        reasons.append(f"pass rate {evidence.pass_rate:.4f} is below {thresholds.min_pass_rate:.4f}")
    if thresholds.max_skipped is not None and evidence.skipped > thresholds.max_skipped:
        reasons.append(f"skipped {evidence.skipped} exceed {thresholds.max_skipped}")
    if thresholds.min_line_coverage is not None:
        if evidence.line_coverage is None:
            reasons.append("line coverage evidence is required but missing")
        elif evidence.line_coverage < thresholds.min_line_coverage:
            reasons.append(
                f"line coverage {evidence.line_coverage:.4f} is below "
                f"{thresholds.min_line_coverage:.4f}"
            )
    evidence.gate_reasons = reasons
    evidence.gate_status = "passed" if not reasons else "blocked"
    return evidence


class QualityManager:
    """Build bounded evidence records and reviewable repair proposals."""

    def __init__(self, *, max_repair_attempts: int = 3, state_store=None):
        if max_repair_attempts < 0 or max_repair_attempts > MAX_REPAIR_ATTEMPTS:
            raise ValueError("max_repair_attempts must be between 0 and 5")
        self.max_repair_attempts = max_repair_attempts
        self.state_store = state_store
        self.evidence: dict[str, QualityEvidence] = {}
        self.proposals: dict[str, RepairProposal] = {}
        self._attempts: dict[tuple[str, str, str], int] = {}

    def ingest(self, *, tenant_id: str, workspace_id: str, test_run_id: str,
               junit_xml: str, coverage_xml: str | None = None,
               repair_cycle_id: str | None = None,
               thresholds: QualityThresholds | None = None) -> dict:
        for value, name in ((tenant_id, "tenant_id"), (workspace_id, "workspace_id"),
                            (test_run_id, "test_run_id")):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        cycle_id = repair_cycle_id or test_run_id
        if not isinstance(cycle_id, str) or not cycle_id.strip() or len(cycle_id) > 128:
            raise ValueError("repair_cycle_id must be a non-empty string up to 128 characters")
        cases = parse_junit_report(junit_xml)
        total = len(cases)
        failures = sum(c.status == "failure" for c in cases)
        errors = sum(c.status == "error" for c in cases)
        skipped = sum(c.status == "skipped" for c in cases)
        passed = total - failures - errors - skipped
        coverage = parse_coverage_xml(coverage_xml) if coverage_xml is not None else None
        report_hash = sha256(junit_xml.encode("utf-8")).hexdigest()
        coverage_hash = (
            sha256(coverage_xml.encode("utf-8")).hexdigest()
            if coverage_xml is not None else None
        )
        evidence = QualityEvidence(
            evidence_id=uuid.uuid4().hex,
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            test_run_id=test_run_id,
            repair_cycle_id=cycle_id,
            created_at=_now(),
            report_sha256=report_hash,
            coverage_report_sha256=coverage_hash,
            total=total,
            passed=passed,
            failures=failures,
            errors=errors,
            skipped=skipped,
            pass_rate=passed / total if total else 0.0,
            line_coverage=coverage,
            cases=[asdict(case) for case in cases],
            diagnostics=classify_failures(cases),
        )
        evaluate_quality_gate(evidence, thresholds or QualityThresholds())
        self.evidence[evidence.evidence_id] = evidence
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="quality_evidence",
                record_id=evidence.evidence_id, payload=asdict(evidence))
        return asdict(evidence)

    def create_repair_proposal(self, *, evidence_id: str, tenant_id: str,
                               instructions: str | None = None) -> dict:
        evidence = self.evidence.get(evidence_id)
        if evidence is None and self.state_store is not None:
            try:
                payload = self.state_store.get(
                    tenant_id=tenant_id, namespace="quality_evidence",
                    record_id=evidence_id)
                evidence = QualityEvidence(**payload)
                self.evidence[evidence_id] = evidence
            except KeyError:
                evidence = None
        if evidence is None or evidence.tenant_id != tenant_id:
            raise PermissionError("quality evidence is not available to this tenant")
        if evidence.gate_status != "blocked":
            raise ValueError("repair proposal is only available for blocked quality gates")
        key = (tenant_id, evidence.workspace_id, evidence.repair_cycle_id)
        attempt = self._attempts.get(key, 0)
        attempt_record_id = f"{evidence.workspace_id}:{evidence.repair_cycle_id}"
        if self.state_store is not None and key not in self._attempts:
            try:
                attempt = int(self.state_store.get(
                    tenant_id=tenant_id, namespace="quality_repair_attempts",
                    record_id=attempt_record_id)["attempts"])
            except KeyError:
                attempt = 0
        if attempt >= self.max_repair_attempts:
            raise RuntimeError("repair attempt budget exhausted")
        if instructions is not None and (
            not isinstance(instructions, str) or len(instructions.encode("utf-8")) > 8000
        ):
            raise ValueError("repair instructions must be at most 8 KiB")
        attempt += 1
        self._attempts[key] = attempt
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="quality_repair_attempts",
                record_id=attempt_record_id, payload={"attempts": attempt})
        affected = [d["test_id"] for d in evidence.diagnostics]
        title = f"Repair failed tests for run {evidence.test_run_id}"
        default = (
            "Analyze the supplied test evidence and propose the smallest safe code change. "
            "Preserve tenant isolation, authorization rules, and existing acceptance criteria. "
            "Do not change tests merely to hide a defect. Do not add credentials or weaken security. "
            "After the change, request the same approved test profile and attach new evidence."
        )
        proposal = RepairProposal(
            proposal_id=uuid.uuid4().hex,
            tenant_id=tenant_id,
            workspace_id=evidence.workspace_id,
            evidence_id=evidence_id,
            attempt_number=attempt,
            max_attempts=self.max_repair_attempts,
            status="proposed",
            title=title,
            instructions=(instructions.strip() + "\n\n" if instructions else "") + default,
            affected_tests=affected,
            diagnostics=evidence.diagnostics,
            created_at=_now(),
            source_report_sha256=evidence.report_sha256,
        )
        self.proposals[proposal.proposal_id] = proposal
        if self.state_store is not None:
            self.state_store.put(
                tenant_id=tenant_id, namespace="quality_repair_proposals",
                record_id=proposal.proposal_id, payload=asdict(proposal))
        return asdict(proposal)

    def get_evidence(self, evidence_id: str, tenant_id: str) -> dict:
        item = self.evidence.get(evidence_id)
        if item is None and self.state_store is not None:
            try:
                item = QualityEvidence(**self.state_store.get(
                    tenant_id=tenant_id, namespace="quality_evidence",
                    record_id=evidence_id))
                self.evidence[evidence_id] = item
            except KeyError:
                item = None
        if item is None or item.tenant_id != tenant_id:
            raise PermissionError("quality evidence is not available to this tenant")
        return asdict(item)

    def get_proposal(self, proposal_id: str, tenant_id: str) -> dict:
        item = self.proposals.get(proposal_id)
        if item is None and self.state_store is not None:
            try:
                item = RepairProposal(**self.state_store.get(
                    tenant_id=tenant_id, namespace="quality_repair_proposals",
                    record_id=proposal_id))
                self.proposals[proposal_id] = item
            except KeyError:
                item = None
        if item is None or item.tenant_id != tenant_id:
            raise PermissionError("repair proposal is not available to this tenant")
        return asdict(item)


def build_quality_tool_router(manager: QualityManager,
                              workspace_registry: dict[str, dict]):
    """Expose tenant-scoped quality evidence and repair planning tools."""
    from lab_app.agent.tool_router import ToolDefinition, ToolRouter

    if not isinstance(workspace_registry, dict) or not workspace_registry:
        raise ValueError("workspace registry must contain assigned workspaces")
    allowed_tenants = tuple(sorted({
        item.get("tenant_id") for item in workspace_registry.values()
        if isinstance(item, dict) and isinstance(item.get("tenant_id"), str)
        and item.get("tenant_id")
    }))
    if not allowed_tenants:
        raise ValueError("workspace registry has no valid tenant assignments")
    router = ToolRouter(max_calls_per_actor=50, max_executions=1000)

    def create_proposal(actor, evidence_id, instructions):
        evidence = manager.get_evidence(evidence_id, actor.tenant_id)
        workspace = workspace_registry.get(evidence["workspace_id"])
        if workspace is None or workspace.get("tenant_id") != actor.tenant_id:
            raise PermissionError("evidence workspace is not assigned to this tenant")
        return manager.create_repair_proposal(
            evidence_id=evidence_id, tenant_id=actor.tenant_id,
            instructions=instructions or None,
        )

    router.register(ToolDefinition(
        "quality_create_repair_proposal",
        "Create a bounded, reviewable repair proposal from failed test evidence",
        create_proposal,
        {"evidence_id": str, "instructions": str},
        required_roles=("engineering_lead", "test_engineer"),
        risk_level="medium",
        with_actor=True,
        allowed_tenants=allowed_tenants,
    ))
    return router
