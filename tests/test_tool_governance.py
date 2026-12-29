"""LAB-004H regressions: test policy, state transitions and adapter boundaries."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
from threading import Event
import unittest

from lab_app.agent.governance_demo import build_router, run_demo
from lab_app.agent.tool_adapters import register_mcp_tool
from lab_app.agent.tool_router import ActorContext, ToolDefinition, ToolRouter


class GovernanceTests(unittest.TestCase):
    def setUp(self):
        self.actor = ActorContext("teacher", "tenant-a", ("teacher",))
        self.reviewer = ActorContext("reviewer", "tenant-a", ("approver",))
        self.calls = []
        self.router = ToolRouter()

        def handler(data):
            self.calls.append(data)
            return {"data": data}

        self.router.register(ToolDefinition("write", "draft", handler, {"data": dict},
                                             required_roles=("teacher",), risk_level="high"))

    def pending(self, key="key"):
        return self.router.submit("write", {"data": {"message": "draft"}},
                                  self.actor, idempotency_key=key)

    def test_approval_updates_original_execution_and_replay(self):
        pending = self.pending()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.pending()["execution_id"], pending["execution_id"])
        detail = self.router.approval_detail(pending["approval_id"], self.reviewer)
        self.assertEqual(detail["args"], {"data": {"message": "draft"}})
        done = self.router.decide(pending["approval_id"], self.reviewer, approved=True)
        self.assertEqual(done["execution_id"], pending["execution_id"])
        self.assertEqual(self.pending()["status"], "succeeded")
        self.assertEqual(len(self.router.executions), 1)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(ValueError):
            self.router.decide(pending["approval_id"], self.reviewer, approved=True)
        trace = self.router.trace(pending["execution_id"], self.actor)
        self.assertEqual([event["action"] for event in trace["events"]],
                         ["submitted", "approval_required", "approved", "started", "succeeded"])
        self.assertNotIn("result", trace)
        self.assertNotIn("idempotency_key", trace)
        self.assertNotIn("draft", json.dumps(trace))

    def test_rejection_is_final_and_replayed(self):
        pending = self.pending()
        done = self.router.decide(pending["approval_id"], self.reviewer, approved=False)
        self.assertEqual(done["execution_id"], pending["execution_id"])
        self.assertEqual(self.pending()["status"], "rejected")
        self.assertFalse(self.calls)
        with self.assertRaises(ValueError):
            self.router.decide(pending["approval_id"], self.reviewer, approved=True)

    def test_same_actor_even_admin_cannot_self_approve(self):
        pending = self.pending()
        with self.assertRaises(PermissionError):
            self.router.decide(pending["approval_id"],
                               ActorContext("teacher", "tenant-a", ("admin",)), approved=True)
        self.assertEqual(self.pending()["status"], "awaiting_approval")

    def test_conflicting_key_and_role_changes(self):
        self.pending()
        with self.assertRaises(ValueError):
            self.router.submit("write", {"data": {"message": "changed"}}, self.actor,
                               idempotency_key="key")
        with self.assertRaises(ValueError):
            self.router.submit("write", {"data": {"message": "draft"}},
                               ActorContext("teacher", "tenant-a", ("teacher", "admin")),
                               idempotency_key="key")

    def test_key_is_scoped_to_actor_and_tenant(self):
        first = self.pending()
        others = [ActorContext("other", "tenant-a", ("teacher",)),
                  ActorContext("teacher", "tenant-b", ("teacher",))]
        for other in others:
            result = self.router.submit("write", {"data": {"message": "draft"}}, other,
                                        idempotency_key="key")
            self.assertNotEqual(result["execution_id"], first["execution_id"])

    def test_payload_and_result_cannot_be_changed_by_caller(self):
        args = {"data": {"message": ["original"]}}
        pending = self.router.submit("write", args, self.actor)
        args["data"]["message"].append("tampered")
        detail = self.router.approval_detail(pending["approval_id"], self.reviewer)
        detail["args"]["data"]["message"].append("tampered")
        result = self.router.decide(pending["approval_id"], self.reviewer, approved=True)
        result["result"]["data"]["message"].append("tampered")
        self.assertEqual(self.router.executions[0].result["data"]["message"], ["original"])
        self.assertEqual(self.calls[0]["message"], ["original"])

    def test_current_roles_are_checked_when_resolver_configured(self):
        router = ToolRouter(resolve_actor=lambda tenant, user: ActorContext(user, tenant, ()))
        router.register(ToolDefinition("write", "draft", lambda: {}, {},
                                       required_roles=("teacher",), risk_level="high"))
        result = router.submit("write", {}, self.actor)
        with self.assertRaises(PermissionError):
            router.decide(result["approval_id"], self.reviewer, approved=True)
        self.assertEqual(router.trace(result["execution_id"], self.actor)["status"],
                         "awaiting_approval")

    def test_role_filtered_catalog_and_denied_tool(self):
        actor = ActorContext("student", "tenant-a", ("student",))
        self.assertEqual(self.router.list_tools(actor), [])
        with self.assertRaises(PermissionError):
            self.router.submit("write", {"data": {}}, actor)
        self.assertFalse(self.router.executions)

    def test_count_budget_and_key_replay(self):
        router = ToolRouter(max_calls_per_actor=1)
        router.register(ToolDefinition("read", "read", lambda: {"ok": True}, {}))
        first = router.submit("read", {}, self.actor, idempotency_key="one")
        self.assertEqual(router.submit("read", {}, self.actor, idempotency_key="one")
                         ["execution_id"], first["execution_id"])
        with self.assertRaises(PermissionError):
            router.submit("read", {}, self.actor, idempotency_key="two")
        self.assertEqual(router.submit("read", {}, self.reviewer)["status"], "succeeded")

    def test_invalid_types_and_result_limit(self):
        router = ToolRouter(max_input_bytes=50, max_result_bytes=20)
        router.register(ToolDefinition("read", "read", lambda x: "a" * 60, {"x": int}))
        with self.assertRaises(ValueError):
            router.submit("read", {"x": True}, self.actor)
        with self.assertRaises(ValueError):
            router.submit("read", {"x": 2, "actor": "fake"}, self.actor)
        result = router.submit("read", {"x": 2}, self.actor)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "ValueError")
        self.assertIsNone(result["result"])
        with self.assertRaises(ValueError):
            self.router.submit("write", {"data": {"x": float("nan")}}, self.actor)
        with self.assertRaises(ValueError):
            router.submit("read", {"x": 10**60}, self.actor)

    def test_error_does_not_expose_exception_text(self):
        def fail():
            raise RuntimeError("internal-secret")
        router = ToolRouter()
        router.register(ToolDefinition("fail", "fail", fail, {}))
        result = router.submit("fail", {}, self.actor, idempotency_key="fail")
        self.assertEqual(result["error"], "RuntimeError")
        self.assertNotIn("internal-secret", json.dumps(result))
        self.assertEqual(router.submit("fail", {}, self.actor, idempotency_key="fail")
                         ["status"], "failed")

    def test_concurrent_identical_submissions_reserve_once(self):
        started, release = Event(), Event()
        calls = []
        def handler():
            calls.append(1)
            started.set()
            if not release.wait(3):
                raise RuntimeError("test timed out")
            return {"ok": True}
        router = ToolRouter()
        router.register(ToolDefinition("read", "read", handler, {}))
        with ThreadPoolExecutor(max_workers=2) as workers:
            future = workers.submit(router.submit, "read", {}, self.actor, idempotency_key="same")
            try:
                self.assertTrue(started.wait(3))
                second = router.submit("read", {}, self.actor, idempotency_key="same")
                self.assertEqual(second["status"], "running")
            finally:
                release.set()
            first = future.result(3)
        self.assertEqual(first["execution_id"], second["execution_id"])
        self.assertEqual(len(calls), 1)

    def test_knowledge_uses_server_claims_and_no_replay(self):
        router = build_router()
        actor = ActorContext("teacher", "school-a", ("teacher",))
        hits = router.submit("knowledge_search", {"query": "RAG", "limit": 5}, actor)
        self.assertEqual([hit["document_id"] for hit in hits["result"]], ["d1"])
        with self.assertRaises(ValueError):
            router.submit("knowledge_search", {"query": "RAG", "limit": 5,
                                                "tenant_id": "school-b"}, actor)
        with self.assertRaises(ValueError):
            router.submit("knowledge_search", {"query": "RAG", "limit": 5}, actor,
                          idempotency_key="stale")


class MockResponse:
    isError = False

    def model_dump(self, *, mode):
        return {"content": [{"type": "text", "text": "demo result"}], "isError": self.isError}


class MockPool:
    def __init__(self, calls, *, remote_error=False, slow=False):
        self.calls, self.remote_error, self.slow = calls, remote_error, slow

    async def call_tool(self, server_name, tool_name, arguments, *, approved=False):
        self.calls.append((server_name, tool_name, arguments, approved))
        if self.slow:
            await asyncio.sleep(1)
        result = MockResponse()
        result.isError = self.remote_error
        return result

    async def close_all(self):
        self.calls.append("closed")


class MCPGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.actor = ActorContext("student", "tenant-a")
        self.reviewer = ActorContext("reviewer", "tenant-a", ("approver",))
        self.calls = []

    def router(self, **options):
        router = ToolRouter()
        register_mcp_tool(router, name="remote", server_name="trusted", remote_tool="detail",
                          parameters={"course_id": str}, allowed_tenants=("tenant-a",),
                          pool_factory=lambda: MockPool(self.calls,
                                                        remote_error=options.get("remote_error", False),
                                                        slow=options.get("slow", False)),
                          timeout_seconds=0.01 if options.get("slow") else 1)
        return router

    def test_no_remote_call_before_approval_and_only_fixed_binding(self):
        router = self.router()
        with self.assertRaises(ValueError):
            router.submit("remote", {"course_id": "AI101", "server_name": "evil"}, self.actor)
        with self.assertRaises(PermissionError):
            router.submit("remote", {"course_id": "AI101"}, ActorContext("student", "tenant-b"))
        pending = router.submit("remote", {"course_id": "AI101"}, self.actor)
        self.assertEqual(self.calls, [])
        result = router.decide(pending["approval_id"], self.reviewer, approved=True)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.calls, [("trusted", "detail", {"course_id": "AI101"}, True), "closed"])

    def test_remote_failure_and_timeout_close_session(self):
        for options, error in [({"remote_error": True}, "MCPToolError"),
                               ({"slow": True}, "TimeoutError")]:
            with self.subTest(options=options):
                router = self.router(**options)
                pending = router.submit("remote", {"course_id": "AI101"}, self.actor)
                result = router.decide(pending["approval_id"], self.reviewer, approved=True)
                self.assertEqual(result["error"], error)
                self.assertEqual(self.calls[-1], "closed")


@unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK not installed")
class LiveMCPGovernanceTests(unittest.TestCase):
    def test_real_stdio_server_via_router(self):
        result = run_demo(enable_mcp=True)
        self.assertEqual(result["mcp"]["status"], "succeeded")
        self.assertIn("AI101", json.dumps(result["mcp"]["result"], ensure_ascii=False))
        self.assertEqual(result["pending"]["execution_id"], result["decided"]["execution_id"])
        self.assertFalse(result["decided"]["result"]["external_publish"])


if __name__ == "__main__":
    unittest.main()
