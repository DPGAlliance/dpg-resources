import asyncio

import pytest
from conftest import classification, fake_model
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from pidemo.adapters.persistence.checkpointer import open_checkpointer
from pidemo.domain.errors import EmptyTextError
from pidemo.domain.triage.graph import build_graph
from pidemo.domain.triage.service import (
    NotAwaitingReview,
    ThreadNotFound,
    TriageService,
)
from pidemo.domain.triage.state import ReviewDecision


def service(*replies) -> TriageService:
    return TriageService(build_graph(fake_model(*replies), InMemorySaver()))


def paused_service() -> tuple[TriageService, str]:
    svc = service(classification("high", "protection"), "Escalation draft.")
    result = asyncio.run(svc.submit("A child is missing."))
    return svc, result.thread_id


def test_low_urgency_completes_with_summary():
    svc = service(classification("low", "wash"), "  Well repaired.  ")
    result = asyncio.run(svc.submit("The village well was repaired."))
    assert result.status == "completed"
    assert result.classification.category == "wash"
    assert result.classification.urgency == "low"
    assert result.draft == "Well repaired."
    assert result.final_text == "Well repaired."


def test_high_urgency_pauses_for_review():
    svc, thread_id = paused_service()
    result = asyncio.run(svc.get(thread_id))
    assert result.status == "awaiting_review"
    assert result.classification.category == "protection"
    assert result.draft == "Escalation draft."
    assert result.final_text is None


def test_approve_uses_draft():
    svc, thread_id = paused_service()
    result = asyncio.run(svc.review(thread_id, ReviewDecision(decision="approve")))
    assert result.status == "completed"
    assert result.final_text == "Escalation draft."


def test_edit_uses_edited_text():
    svc, thread_id = paused_service()
    decision = ReviewDecision(decision="edit", edited_text="Officer version.")
    result = asyncio.run(svc.review(thread_id, decision))
    assert result.status == "completed"
    assert result.final_text == "Officer version."


def test_reject_has_no_final_text():
    svc, thread_id = paused_service()
    result = asyncio.run(svc.review(thread_id, ReviewDecision(decision="reject")))
    assert result.status == "rejected"
    assert result.final_text is None


def test_review_twice_is_rejected():
    svc, thread_id = paused_service()
    asyncio.run(svc.review(thread_id, ReviewDecision(decision="approve")))
    with pytest.raises(NotAwaitingReview):
        asyncio.run(svc.review(thread_id, ReviewDecision(decision="approve")))


def test_unknown_thread():
    svc = service()
    with pytest.raises(ThreadNotFound):
        asyncio.run(svc.get("nope"))
    with pytest.raises(ThreadNotFound):
        asyncio.run(svc.review("nope", ReviewDecision(decision="approve")))


def test_blank_report_is_rejected():
    with pytest.raises(EmptyTextError):
        asyncio.run(service().submit("   "))


def test_failed_run_is_reported_incomplete():
    saver = InMemorySaver()
    svc = TriageService(build_graph(fake_model(), saver))  # no replies: classify fails
    with pytest.raises(RuntimeError):
        asyncio.run(svc.submit("text"))
    # The input was checkpointed, but the run never finished.
    (thread_id,) = saver.storage
    result = asyncio.run(svc.get(thread_id))
    assert result.status == "incomplete"
    assert result.classification is None


def test_edit_requires_text():
    with pytest.raises(ValidationError):
        ReviewDecision(decision="edit")
    with pytest.raises(ValidationError):
        ReviewDecision(decision="edit", edited_text="  ")


def test_paused_review_survives_restart(tmp_path):
    """Pause with one process-like lifetime, resume with a fresh graph and a
    fresh connection on the same SQLite file."""
    path = tmp_path / "state" / "checkpoints.sqlite"

    async def submit() -> str:
        async with open_checkpointer("sqlite", sqlite_path=path) as saver:
            svc = TriageService(
                build_graph(
                    fake_model(classification("high", "protection"), "Draft."), saver
                )
            )
            return (await svc.submit("A child is missing.")).thread_id

    async def review(thread_id: str):
        async with open_checkpointer("sqlite", sqlite_path=path) as saver:
            svc = TriageService(build_graph(fake_model(), saver))
            assert (await svc.get(thread_id)).status == "awaiting_review"
            return await svc.review(thread_id, ReviewDecision(decision="approve"))

    thread_id = asyncio.run(submit())
    result = asyncio.run(review(thread_id))
    assert result.status == "completed"
    assert result.final_text == "Draft."
