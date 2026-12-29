import unittest

from lab_app.agent.software_team import (
    SoftwareProjectRequest,
    decide_software_delivery,
    run_software_team,
    verify_artifact_integrity,
    build_software_tool_router,
)
from lab_app.agent.tool_router import ActorContext


def sample_request():
    return {
        "project_id": "project-demo",
        "tenant_id": "school-a",
        "requester_id": "owner-01",
        "title": "课程管理 API 增加归档能力",
        "goal": "为课程增加归档与恢复能力，并保留操作审计。",
        "scope_in": ["课程归档", "课程恢复", "操作记录"],
        "scope_out": ["批量迁移历史课程"],
        "acceptance_criteria": [
            "已归档课程不出现在默认课程列表",
            "有权限的教师可以恢复课程",
            "归档和恢复操作均记录操作者与时间",
        ],
        "constraints": ["兼容现有 API", "不得删除历史课程数据"],
        "repository_url": "https://github.com/example/course-service",
        "target_branch": "main",
    }


class SoftwareTeamTests(unittest.TestCase):
    def test_offline_team_generates_complete_reviewable_delivery(self):
        result = run_software_team(sample_request())
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(len(result["artifacts"]), 6)
        self.assertEqual(result["review_gate"]["status"], "pending")
        self.assertEqual(result["delivery"]["delivery_status"], "ready_for_human_review")
        self.assertEqual([item["name"] for item in result["team"]], [
            "product_manager", "architect", "developer", "tester", "reviewer",
            "delivery_manager",
        ])
        self.assertEqual(len(result["traces"]), 6)
        self.assertFalse(result["execution_boundary"]["repository_access"])
        self.assertFalse(result["execution_boundary"]["shell_execution"])

    def test_artifacts_are_scoped_and_have_content_hashes(self):
        result = run_software_team(sample_request())
        for artifact in result["artifacts"]:
            self.assertEqual(artifact["tenant_id"], "school-a")
            self.assertEqual(artifact["project_id"], "project-demo")
            self.assertEqual(len(artifact["content_sha256"]), 64)
            self.assertEqual(artifact["status"], "draft")

    def test_independent_same_tenant_reviewer_can_approve_next_stage(self):
        result = run_software_team(sample_request())
        decision = decide_software_delivery(
            result, {"user_id": "reviewer-01", "tenant_id": "school-a",
                     "roles": ["engineering_lead"]},
            approved=True, comment="方案结构完整，进入下一阶段。",
        )
        self.assertEqual(decision["review_gate"]["status"], "approved")
        self.assertEqual(decision["artifact_status"], "approved")
        self.assertEqual(result["delivery"]["delivery_status"], "approved_for_next_stage")
        self.assertFalse(result["delivery"]["release_authorized"])
        self.assertFalse(result["delivery"]["merge_authorized"])
        self.assertFalse(result["delivery"]["deployment_authorized"])

    def test_requester_cannot_approve_own_delivery(self):
        result = run_software_team(sample_request())
        with self.assertRaises(PermissionError):
            decide_software_delivery(
                result, {"user_id": "owner-01", "tenant_id": "school-a",
                         "roles": ["project_owner"]}, approved=True,
            )

    def test_cross_tenant_reviewer_is_rejected(self):
        result = run_software_team(sample_request())
        with self.assertRaises(PermissionError):
            decide_software_delivery(
                result, {"user_id": "reviewer-02", "tenant_id": "school-b",
                         "roles": ["reviewer"]}, approved=True,
            )

    def test_reviewer_role_is_required(self):
        result = run_software_team(sample_request())
        with self.assertRaises(PermissionError):
            decide_software_delivery(
                result, {"user_id": "user-02", "tenant_id": "school-a",
                         "roles": ["developer"]}, approved=True,
            )

    def test_review_gate_is_single_decision(self):
        result = run_software_team(sample_request())
        reviewer = {"user_id": "reviewer-01", "tenant_id": "school-a",
                    "roles": ["reviewer"]}
        decide_software_delivery(result, reviewer, approved=False, comment="补充风险说明")
        with self.assertRaises(ValueError):
            decide_software_delivery(result, reviewer, approved=True)

    def test_missing_acceptance_criteria_is_rejected(self):
        request = sample_request()
        request["acceptance_criteria"] = []
        with self.assertRaises(ValueError):
            run_software_team(request)

    def test_unknown_request_fields_are_rejected(self):
        request = sample_request()
        request["shell_command"] = "echo unsafe"
        with self.assertRaises(ValueError):
            SoftwareProjectRequest.from_dict(request)


    def test_artifact_tampering_blocks_review_without_consuming_gate(self):
        result = run_software_team(sample_request())
        result["artifacts"][0]["content"]["problem_statement"] = "tampered"
        self.assertFalse(verify_artifact_integrity(result["artifacts"][0]))
        with self.assertRaises(ValueError):
            decide_software_delivery(
                result, {"user_id": "reviewer-01", "tenant_id": "school-a",
                         "roles": ["reviewer"]}, approved=True,
            )
        self.assertEqual(result["review_gate"]["status"], "pending")


    def test_tool_router_gates_workspace_intent_after_delivery_review(self):
        result = run_software_team(sample_request())
        reviewer = {"user_id": "reviewer-01", "tenant_id": "school-a",
                    "roles": ["reviewer"]}
        decide_software_delivery(result, reviewer, approved=True)
        router = build_software_tool_router({result["run_id"]: result})
        engineer = ActorContext("lead-01", "school-a", ("engineering_lead",))
        approver = ActorContext("approver-01", "school-a", ("approver",))
        status = router.submit("get_software_delivery_status",
                               {"run_id": result["run_id"]}, engineer)
        self.assertEqual(status["status"], "succeeded")
        pending = router.submit("request_workspace_initialization",
                                {"run_id": result["run_id"]}, engineer)
        self.assertEqual(pending["status"], "awaiting_approval")
        self.assertIsNone(pending["result"])
        completed = router.decide(pending["approval_id"], approver, approved=True)
        self.assertEqual(completed["status"], "succeeded")
        self.assertFalse(completed["result"]["side_effects_executed"])
        self.assertEqual(completed["result"]["next_stage"], "LAB-005B")

    def test_tool_router_prevents_cross_tenant_delivery_lookup(self):
        result = run_software_team(sample_request())
        router = build_software_tool_router({result["run_id"]: result})
        other_tenant = ActorContext("user-b", "school-b", ("engineering_lead",))
        with self.assertRaises(PermissionError):
            router.submit("get_software_delivery_status",
                          {"run_id": result["run_id"]}, other_tenant)

    def test_cross_tenant_workspace_request_never_enters_approval_queue(self):
        result = run_software_team(sample_request())
        decide_software_delivery(
            result,
            {"user_id": "reviewer-01", "tenant_id": "school-a",
             "roles": ["reviewer"]},
            approved=True,
        )
        router = build_software_tool_router({result["run_id"]: result})
        other_tenant = ActorContext("lead-b", "school-b", ("engineering_lead",))
        with self.assertRaises(PermissionError):
            router.submit("request_workspace_initialization",
                          {"run_id": result["run_id"]}, other_tenant)
        self.assertEqual(len(router.approvals), 0)

    def test_rejection_never_authorizes_release(self):
        result = run_software_team(sample_request())
        decision = decide_software_delivery(
            result, {"user_id": "reviewer-01", "tenant_id": "school-a",
                     "roles": ["reviewer"]}, approved=False,
        )
        self.assertEqual(decision["review_gate"]["status"], "rejected")
        self.assertEqual(result["delivery"]["delivery_status"], "rejected")
        self.assertFalse(result["delivery"]["release_authorized"])


if __name__ == "__main__":
    unittest.main()
