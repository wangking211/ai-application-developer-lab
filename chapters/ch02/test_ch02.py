import unittest
from chapters.ch02.attention_demo import scaled_dot_product_attention, softmax
from chapters.ch02.capability_eval import Case, classify, evaluate, sample_cases


class AttentionTests(unittest.TestCase):
    def test_weights_sum_to_one(self):
        weights, _ = scaled_dot_product_attention([1, 0], [[1, 0], [0, 1]], [[1, 0], [0, 1]])
        self.assertAlmostEqual(sum(weights), 1.0)

    def test_identical_keys_are_uniform(self):
        weights, _ = scaled_dot_product_attention([1, 1], [[1, 1], [1, 1]], [[1], [3]])
        self.assertAlmostEqual(weights[0], 0.5)
        self.assertAlmostEqual(weights[1], 0.5)

    def test_dimension_mismatch(self):
        with self.assertRaises(ValueError):
            scaled_dot_product_attention([1, 0], [[1]], [[1]])

    def test_softmax_large_values_stable(self):
        result = softmax([1000, 1001])
        self.assertAlmostEqual(sum(result), 1.0)
        self.assertGreater(result[1], result[0])


class CapabilityTests(unittest.TestCase):
    def test_sample_cases(self):
        report = evaluate(sample_cases())
        self.assertEqual(report["passed"], 4)

    def test_empty_dataset_rejected(self):
        with self.assertRaises(ValueError):
            evaluate([])

    def test_unsupported_answer_detected(self):
        case = Case("X", "grounded", "official date is June", "official date is May", "unsupported")
        self.assertEqual(classify(case), "unsupported")

    def test_explicit_cannot_confirm_is_abstention(self):
        case = Case("Y", "unknown", "", "I cannot confirm the schedule.", "abstain")
        self.assertEqual(classify(case), "abstain")


if __name__ == "__main__":
    unittest.main()
