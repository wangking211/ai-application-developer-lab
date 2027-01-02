"""Small in-memory service; replace with a repository in later exercises."""
from dataclasses import dataclass
from .models import ConsultationItem, utc_now


@dataclass
class DuplicateRequestError(Exception):
    request_id: str


class ConsultationService:
    def __init__(self) -> None:
        self._items: dict[str, ConsultationItem] = {}

    def create(self, request_id: str, question: str, course_code: str) -> ConsultationItem:
        if request_id in self._items:
            raise DuplicateRequestError(request_id)
        item = ConsultationItem(
            request_id=request_id,
            question_preview=question[:80],
            course_code=course_code,
            status="received",
            created_at=utc_now(),
        )
        self._items[request_id] = item
        return item

    def list_page(self, page: int, page_size: int) -> tuple[list[ConsultationItem], int]:
        ordered = sorted(self._items.values(), key=lambda item: item.created_at, reverse=True)
        start = (page - 1) * page_size
        return ordered[start:start + page_size], len(ordered)
