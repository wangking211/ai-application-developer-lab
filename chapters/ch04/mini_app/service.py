"""Application service: deterministic sample behavior, no external model calls."""
import logging
from .errors import ValidationError
from .models import ConsultationDraft, ConsultationRequest


def create_consultation_draft(
    request: ConsultationRequest,
    max_question_length: int = 500,
    logger: logging.Logger | None = None,
) -> ConsultationDraft:
    if not request.request_id.strip():
        raise ValidationError("request_id is required")
    question = request.question.strip()
    if not question:
        raise ValidationError("question is required")
    if max_question_length <= 0:
        raise ValidationError("max_question_length must be positive")
    if len(question) > max_question_length:
        raise ValidationError(f"question exceeds {max_question_length} characters")
    if not request.course_code.strip():
        raise ValidationError("course_code is required")
    requires_review = any(term in question for term in ("退款", "合同", "退费", "法律"))
    answer = (
        "该问题需要课程顾问人工核实，系统不会自动作出承诺。"
        if requires_review else
        "已收到您的课程咨询。我们会依据经审核的课程资料核实后回复。"
    )
    if logger:
        # Deliberately do not log raw question text.
        logger.info("consultation_processed request_id=%s human_review=%s",
                    request.request_id, requires_review)
    return ConsultationDraft(request.request_id, answer, "synthetic-demo-policy", requires_review)
