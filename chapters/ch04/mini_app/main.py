"""Command-line entry point for the CH04 sample application."""
import logging
import uuid
from .config import Settings
from .models import ConsultationRequest
from .service import create_consultation_draft


def main() -> int:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logger = logging.getLogger("ch04.consultation")
    request = ConsultationRequest(
        request_id=f"demo-{uuid.uuid4().hex[:8]}",
        question="请介绍 AI 应用开发工程师基础课程。",
        course_code="AI-APP-101",
    )
    result = create_consultation_draft(
        request, max_question_length=settings.max_question_length, logger=logger
    )
    print(f"request_id: {result.request_id}")
    print(f"answer: {result.answer}")
    print(f"source: {result.source_label}")
    print(f"human_review: {result.requires_human_review}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
