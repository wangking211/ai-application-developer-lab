import unittest
from lab_app.mcp.catalog import search_courses,get_course,request_enrollment

class MCPCatalogTests(unittest.TestCase):
    def test_search_is_read_only_and_filters(self):
        result=search_courses("RAG")
        self.assertEqual([x["course_id"] for x in result],["AI101","RAG201"])
        self.assertEqual([x["course_id"] for x in search_courses("RAG201")],["RAG201"])
    def test_detail_unknown_course(self):
        with self.assertRaises(ValueError): get_course("unknown")
    def test_enrollment_only_requests_approval(self):
        result=request_enrollment("AI101","student-demo-01")
        self.assertEqual(result["status"],"approval_required")
        self.assertIn("不会直接创建报名",result["message"])
    def test_enrollment_rejects_blank_learner(self):
        with self.assertRaises(ValueError): request_enrollment("AI101"," ")

if __name__ == "__main__": unittest.main()
