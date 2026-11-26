"""HTTP interface. Knows the use cases, not the model or storage behind them."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from pidemo.bootstrap import Services, build_services
from pidemo.config import Settings
from pidemo.domain.errors import EmptyTextError
from pidemo.domain.triage.service import (
    NotAwaitingReview,
    ThreadNotFound,
    TriageResult,
)
from pidemo.domain.triage.state import Classification, ReviewDecision, Status

logger = logging.getLogger(__name__)


class SummarizeRequest(BaseModel):
    text: str = Field(min_length=1, max_length=50_000)
    max_sentences: int = Field(default=3, ge=1, le=10)


class SummarizeResponse(BaseModel):
    summary: str
    source_chars: int


class ReportRequest(BaseModel):
    text: str = Field(min_length=1, max_length=50_000)


class ReviewRequest(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    edited_text: str | None = Field(default=None, max_length=50_000)


class ReportResponse(BaseModel):
    thread_id: str
    status: Status
    classification: Classification | None
    draft: str | None
    final_text: str | None

    @classmethod
    def of(cls, result: TriageResult) -> "ReportResponse":
        return cls(
            thread_id=result.thread_id,
            status=result.status,
            classification=result.classification,
            draft=result.draft,
            final_text=result.final_text,
        )


def create_app(services: Services | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if services is not None:
            app.state.services = services
            yield
            return
        async with build_services(Settings()) as built:
            app.state.services = built
            yield

    app = FastAPI(title="pidemo", lifespan=lifespan)

    def services_of(request: Request) -> Services:
        return request.app.state.services

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/summarize")
    async def summarize(body: SummarizeRequest, request: Request) -> SummarizeResponse:
        try:
            result = await services_of(request).summarizer.summarize(
                body.text, max_sentences=body.max_sentences
            )
        except EmptyTextError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        except Exception as e:
            logger.exception("model call failed")
            raise HTTPException(status_code=502, detail="model call failed") from e
        return SummarizeResponse(summary=result.text, source_chars=result.source_chars)

    @app.post("/reports")
    async def submit_report(body: ReportRequest, request: Request) -> ReportResponse:
        try:
            result = await services_of(request).triage.submit(body.text)
        except EmptyTextError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        except Exception as e:
            logger.exception("triage run failed")
            raise HTTPException(status_code=502, detail="triage run failed") from e
        return ReportResponse.of(result)

    @app.get("/reports/{thread_id}")
    async def get_report(thread_id: UUID, request: Request) -> ReportResponse:
        try:
            result = await services_of(request).triage.get(str(thread_id))
        except ThreadNotFound as e:
            raise HTTPException(status_code=404, detail="report not found") from e
        return ReportResponse.of(result)

    @app.post("/reports/{thread_id}/review")
    async def review_report(
        thread_id: UUID, body: ReviewRequest, request: Request
    ) -> ReportResponse:
        try:
            decision = ReviewDecision(
                decision=body.decision, edited_text=body.edited_text
            )
        except ValidationError as e:
            raise HTTPException(
                status_code=422, detail=e.errors(include_url=False)[0]["msg"]
            ) from e
        try:
            result = await services_of(request).triage.review(str(thread_id), decision)
        except ThreadNotFound as e:
            raise HTTPException(status_code=404, detail="report not found") from e
        except NotAwaitingReview as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except Exception as e:
            logger.exception("triage run failed")
            raise HTTPException(status_code=502, detail="triage run failed") from e
        return ReportResponse.of(result)

    return app


app = create_app()


def main() -> None:
    settings = Settings()
    uvicorn.run("pidemo.api:app", host=settings.host, port=settings.port)
