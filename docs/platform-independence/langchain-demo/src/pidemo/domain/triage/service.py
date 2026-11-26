"""Triage use case: start, inspect and review report threads.

A thread is one report's run through the graph, identified by thread_id and
persisted by whatever checkpointer the graph was compiled with.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot

from pidemo.domain.errors import EmptyTextError
from pidemo.domain.triage.state import Classification, ReviewDecision, Status


class ThreadNotFound(LookupError):
    pass


class NotAwaitingReview(RuntimeError):
    pass


@dataclass(frozen=True)
class TriageResult:
    thread_id: str
    status: Status
    classification: Classification | None
    draft: str | None
    final_text: str | None


class TriageService:
    def __init__(
        self, graph: CompiledStateGraph, callbacks: Sequence[BaseCallbackHandler] = ()
    ) -> None:
        self._graph = graph
        self._callbacks = list(callbacks)

    async def submit(self, report: str) -> TriageResult:
        if not report.strip():
            raise EmptyTextError("text must not be blank")
        thread_id = str(uuid4())
        await self._graph.ainvoke({"report": report}, self._config(thread_id))
        return await self.get(thread_id)

    async def get(self, thread_id: str) -> TriageResult:
        return _to_result(thread_id, await self._snapshot(thread_id))

    async def review(self, thread_id: str, decision: ReviewDecision) -> TriageResult:
        snapshot = await self._snapshot(thread_id)
        if not snapshot.interrupts:
            raise NotAwaitingReview(f"thread {thread_id} is not awaiting review")
        await self._graph.ainvoke(
            Command(resume=decision.model_dump()), self._config(thread_id)
        )
        return await self.get(thread_id)

    async def _snapshot(self, thread_id: str) -> StateSnapshot:
        snapshot = await self._graph.aget_state(self._config(thread_id))
        if not snapshot.values:
            raise ThreadNotFound(thread_id)
        return snapshot

    def _config(self, thread_id: str) -> RunnableConfig:
        return RunnableConfig(
            run_name="triage",
            callbacks=self._callbacks,
            configurable={"thread_id": thread_id},
            metadata={"thread_id": thread_id},
        )


def _to_result(thread_id: str, snapshot: StateSnapshot) -> TriageResult:
    values = snapshot.values
    if snapshot.interrupts:
        status: Status = "awaiting_review"
    else:
        # No status and no pending review: the run failed or is still running.
        status = values.get("status", "incomplete")
    classification = values.get("classification")
    return TriageResult(
        thread_id=thread_id,
        status=status,
        classification=Classification(**classification) if classification else None,
        draft=values.get("draft"),
        final_text=values.get("final_text"),
    )
