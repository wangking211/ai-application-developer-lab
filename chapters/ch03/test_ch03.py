import unittest
from chapters.ch03.budget_planner import estimate_cost, estimate_tokens, plan_budget


class TokenTests(unittest.TestCase):
    def test_empty_text(self):
        self.assertEqual(estimate_tokens(""), 0)

    def test_rounds_up(self):
        self.assertEqual(estimate_tokens("abc", 2), 2)

    def test_invalid_ratio(self):
        with self.assertRaises(ValueError):
            estimate_tokens("hello", 0)


class BudgetTests(unittest.TestCase):
    def scenario(self):
        return {"context_window":1000,"system_chars":200,"history_chars":200,
                "retrieval_chars":200,"max_output_tokens":100,
                "safety_margin_tokens":50,"chars_per_token":2}

    def test_budget_fits(self):
        self.assertTrue(plan_budget(self.scenario())["fits"])

    def test_overflow_reported(self):
        scenario = self.scenario()
        scenario["context_window"] = 200
        result = plan_budget(scenario)
        self.assertFalse(result["fits"])
        self.assertGreater(result["overflow_tokens"], 0)

    def test_negative_value_rejected(self):
        scenario = self.scenario()
        scenario["history_chars"] = -1
        with self.assertRaises(ValueError):
            plan_budget(scenario)

    def test_missing_field_rejected(self):
        with self.assertRaises(ValueError):
            plan_budget({"context_window": 10})

    def test_cost_scales_with_calls(self):
        one = estimate_cost(1000,500,1,2,daily_calls=1,days=30)
        ten = estimate_cost(1000,500,1,2,daily_calls=10,days=30)
        self.assertAlmostEqual(ten["period"], one["period"] * 10)

    def test_negative_price_rejected(self):
        with self.assertRaises(ValueError):
            estimate_cost(100,50,-1,2)


if __name__ == "__main__":
    unittest.main()
