"""In-memory service with a distinct idempotency-key boundary."""
from dataclasses import dataclass
import uuid
from .models import ConsultationItem, utc_now


@dataclass
class DuplicateIdempotencyKeyError(Exception):
    idempotency_key: str


class ConsultationService:
    def __init__(self) -> None:
        self._items: dict[str, ConsultationItem] = {}
        self._idempotency_keys: set[str] = set()

    def create(
        self, request_id: str, question: str, course_code: str,
        idempotency_key: str | None = None,
    ) -> ConsultationItem:
        if idempotency_key and idempotency_key in self._idempotency_keys:
            raise DuplicateIdempotencyKeyError(idempotency_key)
        consultation_id = f"con-{uuid.uuid4().hex[:16]}"
        item = ConsultationItem(
            consultation_id=consultation_id,
            request_id=request_id,
            question_preview=question[:80],
            course_code=course_code,
            status="received",
            created_at=utc_now(),
        )
        self._items[consultation_id] = item
        if idempotency_key:
            self._idempotency_keys.add(idempotency_key)
        return item

    def list_page(self, page: int, page_size: int) -> tuple[list[ConsultationItem], int]:
        ordered = sorted(self._items.values(), key=lambda item: item.created_at, reverse=True)
        start = (page - 1) * page_size
        return ordered[start:start + page_size], len(ordered)
