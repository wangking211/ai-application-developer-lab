import unittest
from lab_app.agent.tool_router import ActorContext,ToolDefinition,ToolRouter
from lab_app.agent.demo_tools import lookup_course,draft_course_announcement

class ToolRouterTests(unittest.TestCase):
    def setUp(self):
        self.router=ToolRouter()
        self.router.register(ToolDefinition("lookup_course","Read course",lookup_course,{"course_id":str}))
        self.router.register(ToolDefinition("draft_announcement","Create draft only",draft_course_announcement,{"course_id":str,"message":str},risk_level="high",requires_approval=True))
        self.user=ActorContext("u1","tenant-a",("student",))
        self.approver=ActorContext("admin1","tenant-a",("admin",))
    def test_low_risk_executes(self):
        result=self.router.submit("lookup_course",{"course_id":"AI101"},self.user)
        self.assertEqual(result["status"],"succeeded")
    def test_high_risk_waits_for_approval(self):
        result=self.router.submit("draft_announcement",{"course_id":"AI101","message":"Hello"},self.user)
        self.assertEqual(result["status"],"awaiting_approval")
        self.assertEqual(len(self.router.executions),1)
    def test_approval_executes_safe_draft(self):
        result=self.router.submit("draft_announcement",{"course_id":"AI101","message":"Hello"},self.user)
        decided=self.router.decide(result["approval_id"],self.approver,approved=True)
        self.assertEqual(decided["status"],"succeeded")
        self.assertFalse(decided["result"]["external_publish"])
    def test_non_approver_denied(self):
        result=self.router.submit("draft_announcement",{"course_id":"AI101","message":"Hello"},self.user)
        with self.assertRaises(PermissionError): self.router.decide(result["approval_id"],self.user,approved=True)
    def test_cross_tenant_approval_denied(self):
        result=self.router.submit("draft_announcement",{"course_id":"AI101","message":"Hello"},self.user)
        outsider=ActorContext("x","tenant-b",("admin",))
        with self.assertRaises(PermissionError): self.router.decide(result["approval_id"],outsider,approved=True)
    def test_idempotency(self):
        first=self.router.submit("lookup_course",{"course_id":"AI101"},self.user,idempotency_key="req-1")
        second=self.router.submit("lookup_course",{"course_id":"AI101"},self.user,idempotency_key="req-1")
        self.assertEqual(first["execution_id"],second["execution_id"])
        self.assertTrue(second["idempotent_replay"])
    def test_argument_validation(self):
        with self.assertRaises(ValueError): self.router.submit("lookup_course",{"unexpected":"x"},self.user)
    def test_trace_acl(self):
        result=self.router.submit("lookup_course",{"course_id":"AI101"},self.user)
        with self.assertRaises(PermissionError): self.router.trace(result["execution_id"],ActorContext("u2","tenant-a",()))
        self.assertEqual(self.router.trace(result["execution_id"],self.user)["status"],"succeeded")

if __name__ == "__main__": unittest.main()
