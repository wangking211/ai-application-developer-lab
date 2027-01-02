"""Typed input and output models for the sample consultation app."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ConsultationRequest:
    request_id: str
    question: str
    course_code: str = "GENERAL"


@dataclass(frozen=True)
class ConsultationDraft:
    request_id: str
    answer: str
    source_label: str
    requires_human_review: bool
