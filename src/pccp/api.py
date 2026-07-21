from __future__ import annotations

import hmac
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from .briefing import render_briefing
from .errors import IdentityConflict, ValidationFailure
from .event_store import EventStore
from .local_queue import LocalQueue
from .projection import project
from .sync import sync_once


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: list[dict[str, Any]] = Field(max_length=100)


def _prototype_app(title: str) -> FastAPI:
    app = FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RequestValidationError)
    async def sanitised_validation_error(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": "request rejected"})

    return app


def central_app(store: EventStore, token: str) -> FastAPI:
    app = _prototype_app("PCCP central prototype")

    def authenticate(authorization: str | None = Header(default=None)) -> None:
        expected = f"Bearer {token}"
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorised")

    @app.get("/v1/health", dependencies=[Depends(authenticate)])
    def health() -> dict[str, Any]:
        return {"status": "ok", "event_count": store.count()}

    @app.post("/v1/events/batch", dependencies=[Depends(authenticate)])
    def ingest(request: BatchRequest) -> dict[str, Any]:
        return {"results": store.ingest_batch(request.events)}

    @app.get("/v1/projects/{project_id}/state", dependencies=[Depends(authenticate)])
    def state(project_id: str) -> dict[str, Any]:
        return project(store.events_for_project(project_id), project_id).canonical_dict()

    @app.get(
        "/v1/projects/{project_id}/briefing",
        response_class=PlainTextResponse,
        dependencies=[Depends(authenticate)],
    )
    def briefing(project_id: str) -> str:
        return render_briefing(project(store.events_for_project(project_id), project_id))

    @app.get("/v1/projects/{project_id}/timeline", dependencies=[Depends(authenticate)])
    def timeline(project_id: str) -> dict[str, Any]:
        return {
            "events": [
                event.model_dump(mode="json", exclude_none=True)
                for event in store.events_for_project(project_id)
            ]
        }

    return app


def relay_app(
    queue: LocalQueue, *, central_url: str | None = None, token: str | None = None
) -> FastAPI:
    app = _prototype_app("PCCP relay prototype")

    @app.get("/local/v1/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", **queue.status()}

    @app.get("/local/v1/queue/status")
    def status() -> dict[str, Any]:
        return queue.status()

    @app.post("/local/v1/events")
    def enqueue(raw: dict[str, Any]) -> dict[str, Any]:
        try:
            result = queue.enqueue(raw)
        except ValidationFailure:
            raise HTTPException(status_code=422, detail="event rejected") from None
        except IdentityConflict:
            raise HTTPException(status_code=409, detail="event identity conflict") from None
        return {
            "status": result.status,
            "event": result.event.model_dump(mode="json", exclude_none=True),
        }

    @app.post("/local/v1/sync")
    def sync() -> dict[str, Any]:
        if not central_url:
            raise HTTPException(status_code=503, detail="central endpoint not configured")
        try:
            return sync_once(queue, central_url=central_url, token=token)
        except Exception:
            raise HTTPException(
                status_code=503, detail="synchronisation failed; local events remain durable"
            ) from None

    return app
