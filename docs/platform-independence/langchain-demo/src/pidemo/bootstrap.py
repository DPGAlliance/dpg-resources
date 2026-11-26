"""Composition root: the only place that turns configuration into concrete
model, persistence and observability implementations."""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver

from pidemo.adapters.observability.langsmith import configure_langsmith
from pidemo.adapters.observability.local_log import JsonlTraceHandler
from pidemo.adapters.persistence.checkpointer import open_checkpointer
from pidemo.config import Settings
from pidemo.domain.summarize import Summarizer
from pidemo.domain.triage.graph import build_graph
from pidemo.domain.triage.service import TriageService


@dataclass(frozen=True)
class Services:
    summarizer: Summarizer
    triage: TriageService


def build_chat_model(settings: Settings) -> BaseChatModel:
    kwargs = {"temperature": settings.llm_temperature}
    if settings.llm_base_url:
        kwargs["base_url"] = settings.llm_base_url
    return init_chat_model(
        settings.llm_model, model_provider=settings.llm_provider, **kwargs
    )


def build_callbacks(settings: Settings) -> list[BaseCallbackHandler]:
    api_key = settings.langsmith_api_key
    configure_langsmith(
        enabled=settings.tracing == "langsmith",
        api_key=api_key.get_secret_value() if api_key else None,
    )
    if settings.tracing == "local":
        return [JsonlTraceHandler(settings.trace_log_path)]
    return []


def build_checkpointer(
    settings: Settings,
) -> AbstractAsyncContextManager[BaseCheckpointSaver]:
    url = settings.postgres_url
    return open_checkpointer(
        settings.checkpointer,
        sqlite_path=settings.sqlite_path,
        postgres_url=url.get_secret_value() if url else None,
    )


@asynccontextmanager
async def build_services(settings: Settings) -> AsyncIterator[Services]:
    """Build every use case from one model and one tracing setup. The context
    keeps the checkpointer's database connections open while the app runs."""
    model = build_chat_model(settings)
    callbacks = build_callbacks(settings)
    async with build_checkpointer(settings) as checkpointer:
        yield Services(
            summarizer=Summarizer(model, callbacks=callbacks),
            triage=TriageService(build_graph(model, checkpointer), callbacks=callbacks),
        )
