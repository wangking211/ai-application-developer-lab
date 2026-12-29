"""Optional FastAPI router for verified GitHub webhook ingress.

Mount this router only after trusted server bootstrap has created ingress with
a secret-manager-backed webhook secret and an allowlisted repository->tenant
resolver. Never expose the secret through API request models or Agent tools.
"""
from fastapi import APIRouter, HTTPException, Request

from lab_app.agent.github_webhook import (
    GitHubWebhookIngress, MAX_WEBHOOK_BYTES,
)


def create_github_webhook_router(ingress: GitHubWebhookIngress) -> APIRouter:
    if not isinstance(ingress, GitHubWebhookIngress):
        raise ValueError("a configured GitHubWebhookIngress is required")
    router = APIRouter()

    @router.post("/webhooks/github")
    async def receive_github_webhook(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > MAX_WEBHOOK_BYTES:
                raise HTTPException(status_code=413, detail="webhook body too large")
        try:
            result = ingress.accept(
                raw_body=bytes(raw),
                signature_header=request.headers.get("x-hub-signature-256", ""),
                delivery_id=request.headers.get("x-github-delivery", ""),
                event_name=request.headers.get("x-github-event", ""),
            )
            return result
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            # Avoid exposing internal exceptions or secret-bearing configuration.
            raise HTTPException(status_code=503, detail="webhook ingress unavailable") from exc

    return router
