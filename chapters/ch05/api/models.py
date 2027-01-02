"""Request and response schemas for the CH05 API."""
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field


class ConsultationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    course_code: str = Field(default="GENERAL", min_length=1, max_length=40)


class ConsultationItem(BaseModel):
    consultation_id: str
    request_id: str
    question_preview: str
    course_code: str
    status: str
    created_at: datetime


class ConsultationCreated(BaseModel):
    item: ConsultationItem
    request_id: str


class Pagination(BaseModel):
    items: list[ConsultationItem]
    page: int
    page_size: int
    total: int
    total_pages: int


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[dict] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    error: ErrorDetail
    request_id: str


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
