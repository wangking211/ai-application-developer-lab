import unittest

from lab_app.agent.quality import (
    QualityManager, QualityThresholds, build_quality_tool_router,
    parse_coverage_xml, parse_junit_report,
)
from lab_app.agent.tool_router import ActorContext


PASS_XML = """<testsuites><testsuite name="unit" tests="2">
<testcase classname="pkg.test_math" name="test_add" time="0.01"/>
<testcase classname="pkg.test_math" name="test_sub" time="0.02"/>
</testsuite></testsuites>"""

FAIL_XML = """<testsuites><testsuite name="unit" tests="3">
<testcase classname="pkg.test_api" name="test_denied" time="0.01">
<failure message="AssertionError: expected 403 but got 200">assert response.status == 403</failure>
</testcase>
<testcase classname="pkg.test_import" name="test_module">
<error message="ModuleNotFoundError: No module named x">import x</error>
</testcase>
<testcase classname="pkg.test_skip" name="test_optional"><skipped message="optional"/></testcase>
</testsuite></testsuites>"""

COVERAGE_XML = '<coverage lines-covered="80" lines-valid="100"/>'


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.manager = QualityManager(max_repair_attempts=2)

    def ingest_failures(self):
        return self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="run-001", junit_xml=FAIL_XML,
            thresholds=QualityThresholds(
                min_pass_rate=1.0, max_failures=0, max_errors=0,
                max_skipped=0,
            ),
        )

    def test_parse_junit_and_classify_failures(self):
        cases = parse_junit_report(FAIL_XML)
        self.assertEqual([c.status for c in cases], ["failure", "error", "skipped"])
        result = self.ingest_failures()
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["passed"], 0)
        self.assertEqual(result["failures"], 1)
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(result["gate_status"], "blocked")
        categories = {d["category"] for d in result["diagnostics"]}
        self.assertIn("assertion_or_behavior", categories)
        self.assertIn("dependency_or_import", categories)

    def test_passed_gate_with_coverage(self):
        result = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="run-002", junit_xml=PASS_XML,
            coverage_xml=COVERAGE_XML,
            thresholds=QualityThresholds(
                min_pass_rate=1.0, min_line_coverage=0.75,
            ),
        )
        self.assertEqual(result["gate_status"], "passed")
        self.assertAlmostEqual(result["line_coverage"], 0.8)
        self.assertIsNotNone(result["coverage_report_sha256"])

    def test_missing_coverage_blocks_required_coverage_gate(self):
        result = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="run-003", junit_xml=PASS_XML,
            thresholds=QualityThresholds(min_line_coverage=0.8),
        )
        self.assertEqual(result["gate_status"], "blocked")
        self.assertTrue(any("missing" in x for x in result["gate_reasons"]))

    def test_invalid_or_unsafe_xml_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_junit_report("<!DOCTYPE x [<!ENTITY y SYSTEM 'file:///etc/passwd'>]><testsuites/>")
        with self.assertRaises(ValueError):
            parse_junit_report("<testsuites><testsuite/></testsuites>")
        with self.assertRaises(ValueError):
            parse_coverage_xml('<coverage lines-covered="5" lines-valid="0"/>')

    def test_report_size_and_case_count_are_bounded(self):
        with self.assertRaises(ValueError):
            parse_junit_report(" " * (2 * 1024 * 1024 + 1))
        many = "<testsuite>" + "<testcase name='x'/>" * 10001 + "</testsuite>"
        with self.assertRaises(ValueError):
            parse_junit_report(many)

    def test_repair_proposal_is_bounded_and_preserves_security_constraints(self):
        evidence = self.ingest_failures()
        proposal = self.manager.create_repair_proposal(
            evidence_id=evidence["evidence_id"], tenant_id="tenant-a")
        self.assertEqual(proposal["attempt_number"], 1)
        self.assertEqual(proposal["status"], "proposed")
        self.assertIn("Do not change tests merely to hide a defect", proposal["instructions"])
        self.assertEqual(proposal["source_report_sha256"], evidence["report_sha256"])
        self.manager.create_repair_proposal(
            evidence_id=evidence["evidence_id"], tenant_id="tenant-a")
        with self.assertRaises(RuntimeError):
            self.manager.create_repair_proposal(
                evidence_id=evidence["evidence_id"], tenant_id="tenant-a")

    def test_repair_budget_is_scoped_to_explicit_repair_cycle(self):
        first = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="cycle-1-run-1", repair_cycle_id="cycle-1",
            junit_xml=FAIL_XML)
        self.manager.create_repair_proposal(
            evidence_id=first["evidence_id"], tenant_id="tenant-a")
        second = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="cycle-1-run-2", repair_cycle_id="cycle-1",
            junit_xml=FAIL_XML)
        self.manager.create_repair_proposal(
            evidence_id=second["evidence_id"], tenant_id="tenant-a")
        with self.assertRaises(RuntimeError):
            self.manager.create_repair_proposal(
                evidence_id=second["evidence_id"], tenant_id="tenant-a")
        third = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="cycle-2-run-1", repair_cycle_id="cycle-2",
            junit_xml=FAIL_XML)
        proposal = self.manager.create_repair_proposal(
            evidence_id=third["evidence_id"], tenant_id="tenant-a")
        self.assertEqual(proposal["attempt_number"], 1)

    def test_tenant_scope_is_enforced_for_evidence_and_proposals(self):
        evidence = self.ingest_failures()
        with self.assertRaises(PermissionError):
            self.manager.get_evidence(evidence["evidence_id"], "tenant-b")
        with self.assertRaises(PermissionError):
            self.manager.create_repair_proposal(
                evidence_id=evidence["evidence_id"], tenant_id="tenant-b")

    def test_passed_gate_cannot_create_repair_proposal(self):
        evidence = self.manager.ingest(
            tenant_id="tenant-a", workspace_id="workspace-a",
            test_run_id="run-pass", junit_xml=PASS_XML)
        with self.assertRaises(ValueError):
            self.manager.create_repair_proposal(
                evidence_id=evidence["evidence_id"], tenant_id="tenant-a")

    def test_quality_tool_router_rejects_unregistered_evidence_workspace(self):
        failed = self.ingest_failures()
        router = build_quality_tool_router(
            self.manager, {"some-other-workspace": {"tenant_id": "tenant-a"}})
        lead = ActorContext("lead-a", "tenant-a", ("engineering_lead",))
        denied = router.submit("quality_create_repair_proposal", {
            "evidence_id": failed["evidence_id"], "instructions": "",
        }, lead)
        self.assertEqual(denied["status"], "failed")
        self.assertEqual(denied["error"], "PermissionError")
        self.assertEqual(len(self.manager.proposals), 0)

    def test_quality_tool_router_limits_tenant_and_role(self):
        failed = self.ingest_failures()
        router = build_quality_tool_router(
            self.manager, {"workspace-a": {"tenant_id": "tenant-a"}})
        lead = ActorContext("lead-a", "tenant-a", ("engineering_lead",))
        outsider = ActorContext("lead-b", "tenant-b", ("engineering_lead",))
        proposal = router.submit("quality_create_repair_proposal", {
            "evidence_id": failed["evidence_id"], "instructions": "",
        }, lead)
        self.assertEqual(proposal["status"], "succeeded")
        with self.assertRaises(PermissionError):
            router.submit("quality_create_repair_proposal", {
                "evidence_id": failed["evidence_id"], "instructions": "",
            }, outsider)


if __name__ == "__main__":
    unittest.main()
