import unittest
from lab_app.agent.team import AgentDefinition,AgentTeam,TeamTask
from lab_app.agent.team_demo import run_demo

class AgentTeamTests(unittest.TestCase):
    def test_research_report_demo(self):
        result=run_demo()
        self.assertEqual(result.status,"succeeded")
        self.assertEqual([x.task_id for x in result.traces],["research","analysis","review","report"])
        self.assertIn("report",result.outputs)
    def test_dependency_cycle_rejected_before_execution(self):
        called=[]; team=AgentTeam(); team.register(AgentDefinition("a","agent",(),lambda t,c: called.append(1) or {}))
        with self.assertRaises(ValueError): team.run([TeamTask("x","a","x",("y",)),TeamTask("y","a","y",("x",))],tenant_id="t",user_input="q")
        self.assertEqual(called,[])
    def test_retry_then_success(self):
        calls=[]
        def flaky(task,context):
            calls.append(1)
            if len(calls)==1: raise RuntimeError("temporary")
            return {"ok":True}
        team=AgentTeam(); team.register(AgentDefinition("flaky","worker",(),flaky))
        result=team.run([TeamTask("t1","flaky","do it",max_retries=1)],tenant_id="t",user_input="test")
        self.assertEqual(result.status,"succeeded"); self.assertEqual(result.traces[0].attempts,2)
    def test_failure_stops_downstream_tasks(self):
        team=AgentTeam(); team.register(AgentDefinition("bad","worker",(),lambda t,c: (_ for _ in ()).throw(RuntimeError())))
        team.register(AgentDefinition("next","worker",(),lambda t,c: {"ok":True}))
        result=team.run([TeamTask("a","bad","fail"),TeamTask("b","next","blocked",("a",))],tenant_id="t",user_input="x")
        self.assertEqual(result.status,"failed"); self.assertNotIn("b",result.outputs)
    def test_unknown_dependency_and_agent_rejected(self):
        team=AgentTeam(); team.register(AgentDefinition("a","worker",(),lambda t,c: {}))
        with self.assertRaises(ValueError): team.run([TeamTask("a1","a","x",("missing",))],tenant_id="t",user_input="x")
        with self.assertRaises(ValueError): team.run([TeamTask("a1","missing","x")],tenant_id="t",user_input="x")

if __name__ == "__main__": unittest.main()
