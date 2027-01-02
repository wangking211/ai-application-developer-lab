import json
import unittest
from pathlib import Path

from chapters.ch01.validate_scenario import validate_scenario

EXAMPLE = Path(__file__).parent / "education_course_consulting.json"


class ScenarioCanvasTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def test_synthetic_example_is_valid(self):
        self.assertEqual(validate_scenario(self.data), [])

    def test_rejects_missing_ai_fit_boolean(self):
        self.data["ai_fit"]["lawful_data_source"] = "yes"
        self.assertIn("ai_fit.lawful_data_source must be a boolean", validate_scenario(self.data))

    def test_rejects_too_few_success_metrics(self):
        self.data["success_metrics"] = self.data["success_metrics"][:2]
        self.assertIn("success_metrics must contain at least 3 metrics", validate_scenario(self.data))

    def test_rejects_missing_risk_owner(self):
        self.data["risks"][0]["owner"] = ""
        self.assertIn("risks[0].owner must be a non-empty string", validate_scenario(self.data))

    def test_rejects_non_object_root(self):
        self.assertEqual(validate_scenario(["not", "an", "object"]), ["root must be a JSON object"])


if __name__ == "__main__":
    unittest.main()
