import unittest

from lab_app.agent.github_pr_policy import evaluate_pr_readiness


class PullRequestPolicyTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "state": "open", "merged": False, "draft": False,
            "head_matches_reviewed_manifest": True,
            "unresolved_threads": 0,
            "checks": [{"context": "unit-tests", "state": "success"}],
            "workflow_runs": [],
        }
        self.protection = {
            "required_pull_request_reviews": {
                "required_approving_review_count": 1},
            "required_status_checks": {"contexts": ["unit-tests"], "checks": []},
        }
        self.reviews = [{"user": {"login": "reviewer"},
                         "state": "APPROVED", "submitted_at": "2026-12-29T10:00:00Z"}]

    def test_ready_only_when_all_gates_pass(self):
        result = evaluate_pr_readiness(
            snapshot=self.snapshot, branch_protection=self.protection,
            reviews=self.reviews)
        self.assertTrue(result["ready_for_human_approval"])
        self.assertFalse(result["automatic_merge_permitted"])

    def test_unknown_branch_protection_fails_closed(self):
        result = evaluate_pr_readiness(
            snapshot=self.snapshot, branch_protection=None,
            reviews=self.reviews)
        self.assertFalse(result["ready_for_human_approval"])
        self.assertIn("Branch protection could not be verified", result["reasons"])

    def test_stale_head_manifest_blocks(self):
        snapshot = dict(self.snapshot, head_matches_reviewed_manifest=False)
        result = evaluate_pr_readiness(
            snapshot=snapshot, branch_protection=self.protection,
            reviews=self.reviews)
        self.assertFalse(result["ready_for_human_approval"])

    def test_unresolved_threads_and_requested_changes_block(self):
        snapshot = dict(self.snapshot, unresolved_threads=1)
        reviews = self.reviews + [{"user": {"login": "reviewer-2"},
                                   "state": "CHANGES_REQUESTED",
                                   "submitted_at": "2026-12-29T11:00:00Z"}]
        result = evaluate_pr_readiness(
            snapshot=snapshot, branch_protection=self.protection,
            reviews=reviews)
        self.assertFalse(result["ready_for_human_approval"])
        self.assertTrue(any("requested changes" in x for x in result["reasons"]))

    def test_missing_required_check_blocks(self):
        snapshot = dict(self.snapshot, checks=[])
        result = evaluate_pr_readiness(
            snapshot=snapshot, branch_protection=self.protection,
            reviews=self.reviews)
        self.assertFalse(result["ready_for_human_approval"])
        self.assertTrue(any("unit-tests" in x for x in result["reasons"]))

    def test_latest_review_by_each_reviewer_wins(self):
        reviews = [
            {"user": {"login": "reviewer"}, "state": "APPROVED",
             "submitted_at": "2026-12-29T10:00:00Z"},
            {"user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED",
             "submitted_at": "2026-12-29T11:00:00Z"},
        ]
        result = evaluate_pr_readiness(
            snapshot=self.snapshot, branch_protection=self.protection,
            reviews=reviews)
        self.assertFalse(result["ready_for_human_approval"])


if __name__ == "__main__":
    unittest.main()
