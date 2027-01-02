"""FastAPI application for the CH05 HTTP/API exercise."""
import logging
import re
import time
import uuid
from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .models import ConsultationCreate, ConsultationCreated, ErrorDetail, ErrorResponse, Pagination
from .service import ConsultationService, DuplicateIdempotencyKeyError

logger = logging.getLogger("ch05.api")
app = FastAPI(
    title="CH05 Course Consultation API",
    version="1.0.0",
    description="Synthetic training API. No real learner data or external model calls.",
)
service = ConsultationService()
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def new_request_id() -> str:
    return f"req-{uuid.uuid4().hex[:16]}"


@app.middleware("http")
async def request_context(request: Request, call_next):
    candidate = request.headers.get("X-Request-ID", "")
    request_id = candidate if REQUEST_ID_PATTERN.fullmatch(candidate) else new_request_id()
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    logger.info("http_request request_id=%s method=%s path=%s status=%s elapsed_ms=%s",
                request_id, request.method, getattr(request.scope.get("route"), "path", "<unmatched>"), response.status_code, elapsed_ms)
    return response


def error_payload(request_id: str, code: str, message: str, details: list[dict] | None = None):
    return ErrorResponse(
        error=ErrorDetail(code=code, message=message, details=details or []),
        request_id=request_id,
    ).model_dump(mode="json")


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    details = [
        {"field": ".".join(str(part) for part in err.get("loc", ())), "type": err.get("type", "invalid")}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=error_payload(request.state.request_id, "VALIDATION_ERROR",
                              "Request validation failed.", details),
    )


@app.exception_handler(DuplicateIdempotencyKeyError)
async def duplicate_error_handler(request: Request, exc: DuplicateIdempotencyKeyError):
    return JSONResponse(
        status_code=409,
        content=error_payload(request.state.request_id, "DUPLICATE_IDEMPOTENCY_KEY",
                              "This idempotency key has already been used."),
    )


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception):
    logger.error("unhandled_error request_id=%s", request.state.request_id)
    return JSONResponse(
        status_code=500,
        headers={"X-Request-ID": request.state.request_id},
        content=error_payload(request.state.request_id, "INTERNAL_ERROR",
                              "An unexpected server error occurred."),
    )


@app.get("/health", tags=["system"])
async def health():
    return {"status": "ok"}


@app.post("/api/v1/consultations", response_model=ConsultationCreated, status_code=201)
async def create_consultation(
    payload: ConsultationCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if idempotency_key is not None and not IDEMPOTENCY_KEY_PATTERN.fullmatch(idempotency_key):
        return JSONResponse(
            status_code=422,
            content=error_payload(request.state.request_id, "INVALID_IDEMPOTENCY_KEY",
                                  "Idempotency-Key must be 1-128 safe characters."),
        )
    item = service.create(
        request.state.request_id, payload.question, payload.course_code, idempotency_key
    )
    return ConsultationCreated(item=item, request_id=request.state.request_id)


@app.get("/api/v1/consultations", response_model=Pagination)
async def list_consultations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
):
    items, total = service.list_page(page, page_size)
    total_pages = (total + page_size - 1) // page_size
    return Pagination(items=items, page=page, page_size=page_size,
                      total=total, total_pages=total_pages)
