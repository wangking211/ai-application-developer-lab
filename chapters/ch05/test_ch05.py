import unittest
from fastapi.testclient import TestClient

from chapters.ch05.api.main import app, service


class ConsultationApiTests(unittest.TestCase):
    def setUp(self):
        service._items.clear()
        self.client = TestClient(app)

    def test_health_endpoint(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")
        self.assertTrue(response.headers.get("X-Request-ID"))

    def test_create_returns_201_and_echoes_request_id(self):
        response = self.client.post(
            "/api/v1/consultations",
            headers={"X-Request-ID": "lab-req-001"},
            json={"question": "课程介绍", "course_code": "AI101"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["request_id"], "lab-req-001")
        self.assertEqual(response.headers["X-Request-ID"], "lab-req-001")

    def test_create_generates_request_id_when_missing(self):
        response = self.client.post("/api/v1/consultations", json={"question": "课程介绍"})
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["request_id"].startswith("req-"))

    def test_invalid_request_id_is_replaced(self):
        response = self.client.get("/health", headers={"X-Request-ID": "bad id with spaces"})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.headers["X-Request-ID"], "bad id with spaces")

    def test_duplicate_request_id_returns_409(self):
        payload = {"question": "课程介绍", "course_code": "AI101"}
        self.client.post("/api/v1/consultations", headers={"X-Request-ID": "duplicate-1"}, json=payload)
        response = self.client.post("/api/v1/consultations", headers={"X-Request-ID": "duplicate-1"}, json=payload)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "DUPLICATE_REQUEST")

    def test_empty_question_returns_standard_422(self):
        response = self.client.post("/api/v1/consultations", json={"question": "   "})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("request_id", response.json())

    def test_unknown_fields_are_rejected(self):
        response = self.client.post(
            "/api/v1/consultations", json={"question": "课程介绍", "unexpected": True}
        )
        self.assertEqual(response.status_code, 422)

    def test_pagination_and_total(self):
        for index in range(3):
            self.client.post(
                "/api/v1/consultations",
                headers={"X-Request-ID": f"page-{index}"},
                json={"question": f"课程问题{index}"},
            )
        response = self.client.get("/api/v1/consultations?page=1&page_size=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["items"]), 2)
        self.assertEqual(response.json()["total"], 3)
        self.assertEqual(response.json()["total_pages"], 2)

    def test_invalid_page_is_rejected(self):
        response = self.client.get("/api/v1/consultations?page=0")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "VALIDATION_ERROR")

    def test_page_size_over_limit_is_rejected(self):
        response = self.client.get("/api/v1/consultations?page_size=101")
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
