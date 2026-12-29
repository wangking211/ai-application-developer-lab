import json
import unittest
from lab_app.agent.llm import ChatMessage,MockChatModel,OpenAICompatibleChatModel
from lab_app.agent.planner import plan_tasks

class FixedModel:
    def __init__(self,text): self.text=text
    def complete(self,messages,temperature=0.2): return self.text

class LLMPlannerTests(unittest.TestCase):
    def test_mock_model_offline(self):
        self.assertIn("MOCK",MockChatModel().complete([ChatMessage("user","hello")]))
    def test_provider_requires_configuration(self):
        with self.assertRaises(ValueError): OpenAICompatibleChatModel(api_key="",model="")
    def test_valid_plan(self):
        plan={"tasks":[{"id":"r","role":"researcher","instruction":"research","depends_on":[]},{"id":"w","role":"writer","instruction":"write","depends_on":["r"]}]}
        self.assertEqual(len(plan_tasks(FixedModel(json.dumps(plan)),"test")),2)
    def test_disallowed_role_rejected(self):
        plan={"tasks":[{"id":"x","role":"shell","instruction":"run command","depends_on":[]}]}
        with self.assertRaises(ValueError): plan_tasks(FixedModel(json.dumps(plan)),"test")
    def test_invalid_dependency_rejected(self):
        plan={"tasks":[{"id":"x","role":"writer","instruction":"write","depends_on":["missing"]}]}
        with self.assertRaises(ValueError): plan_tasks(FixedModel(json.dumps(plan)),"test")
    def test_invalid_json_rejected(self):
        with self.assertRaises(ValueError): plan_tasks(FixedModel("not json"),"test")

if __name__ == "__main__": unittest.main()
