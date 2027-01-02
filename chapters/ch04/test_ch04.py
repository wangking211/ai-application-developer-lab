import logging
import os
import unittest
from io import StringIO
from unittest.mock import patch

from chapters.ch04.mini_app.config import Settings
from chapters.ch04.mini_app.errors import ConfigurationError, ValidationError
from chapters.ch04.mini_app.models import ConsultationRequest
from chapters.ch04.mini_app.service import create_consultation_draft


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings.from_env(), Settings())

    def test_reads_environment(self):
        env = {"APP_ENV": "test", "LOG_LEVEL": "DEBUG", "MAX_QUESTION_LENGTH": "120"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(Settings.from_env().max_question_length, 120)

    def test_invalid_environment(self):
        with patch.dict(os.environ, {"APP_ENV": "staging"}, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_invalid_log_level(self):
        with patch.dict(os.environ, {"LOG_LEVEL": "LOUD"}, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_non_integer_limit(self):
        with patch.dict(os.environ, {"MAX_QUESTION_LENGTH": "many"}, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()

    def test_non_positive_limit(self):
        with patch.dict(os.environ, {"MAX_QUESTION_LENGTH": "0"}, clear=True):
            with self.assertRaises(ConfigurationError):
                Settings.from_env()


class ServiceTests(unittest.TestCase):
    def test_normal_request(self):
        result = create_consultation_draft(ConsultationRequest("r-1", "课程介绍", "AI101"))
        self.assertFalse(result.requires_human_review)
        self.assertEqual(result.request_id, "r-1")

    def test_high_risk_request_routes_to_human(self):
        result = create_consultation_draft(ConsultationRequest("r-2", "我想申请退款"))
        self.assertTrue(result.requires_human_review)

    def test_empty_request_id(self):
        with self.assertRaises(ValidationError):
            create_consultation_draft(ConsultationRequest(" ", "课程介绍"))

    def test_empty_question(self):
        with self.assertRaises(ValidationError):
            create_consultation_draft(ConsultationRequest("r-3", "   "))

    def test_question_too_long(self):
        with self.assertRaises(ValidationError):
            create_consultation_draft(ConsultationRequest("r-4", "x" * 6), max_question_length=5)

    def test_empty_course_code(self):
        with self.assertRaises(ValidationError):
            create_consultation_draft(ConsultationRequest("r-5", "课程介绍", " "))

    def test_invalid_runtime_limit(self):
        with self.assertRaises(ValidationError):
            create_consultation_draft(ConsultationRequest("r-6", "课程介绍"), max_question_length=0)

    def test_logs_request_id_without_question(self):
        stream = StringIO()
        logger = logging.getLogger("ch04.test.redaction")
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        handler = logging.StreamHandler(stream)
        logger.addHandler(handler)
        try:
            create_consultation_draft(ConsultationRequest("r-private", "私密问题内容"), logger=logger)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(previous_level)
        output = stream.getvalue()
        self.assertIn("r-private", output)
        self.assertNotIn("私密问题内容", output)


if __name__ == "__main__":
    unittest.main()
