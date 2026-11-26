from conftest import classification, fake_model
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from pidemo.api import create_app
from pidemo.bootstrap import Services
from pidemo.domain.summarize import Summarizer
from pidemo.domain.triage.graph import build_graph
from pidemo.domain.triage.service import TriageService

UNKNOWN = "00000000-0000-4000-8000-000000000000"


class FailingSummarizer:
    async def summarize(self, text, max_sentences=3):
        raise ConnectionError("model unreachable")


def client(summarizer=None, triage_replies=()) -> TestClient:
    triage = TriageService(build_graph(fake_model(*triage_replies), InMemorySaver()))
    services = Services(
        summarizer=summarizer or Summarizer(fake_model()), triage=triage
    )
    return TestClient(create_app(services))


def test_healthz():
    with client() as c:
        assert c.get("/healthz").json() == {"status": "ok"}


# /summarize (unchanged behavior)


def test_summarize():
    with client(Summarizer(fake_model("Short."))) as c:
        resp = c.post("/summarize", json={"text": "Long text.", "max_sentences": 1})
    assert resp.status_code == 200
    assert resp.json() == {"summary": "Short.", "source_chars": 10}


def test_blank_text_is_422():
    with client() as c:
        assert c.post("/summarize", json={"text": "  "}).status_code == 422


def test_model_failure_is_502():
    with client(FailingSummarizer()) as c:
        resp = c.post("/summarize", json={"text": "x"})
    assert resp.status_code == 502
    assert "unreachable" not in resp.text


# /reports


def test_low_urgency_report_completes():
    with client(triage_replies=[classification("low"), "Summary."]) as c:
        resp = c.post("/reports", json={"text": "Clinic restocked."})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["classification"] == {
        "category": "health",
        "urgency": "low",
        "language": "English",
    }
    assert body["final_text"] == "Summary."


def test_high_urgency_report_review_flow():
    replies = [classification("high", "protection"), "Draft."]
    with client(triage_replies=replies) as c:
        submitted = c.post("/reports", json={"text": "A child is missing."}).json()
        assert submitted["status"] == "awaiting_review"
        thread_id = submitted["thread_id"]

        fetched = c.get(f"/reports/{thread_id}")
        assert fetched.status_code == 200
        assert fetched.json() == submitted

        edit_without_text = c.post(
            f"/reports/{thread_id}/review", json={"decision": "edit"}
        )
        assert edit_without_text.status_code == 422

        reviewed = c.post(
            f"/reports/{thread_id}/review",
            json={"decision": "edit", "edited_text": "Officer note."},
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == "completed"
        assert reviewed.json()["final_text"] == "Officer note."

        again = c.post(f"/reports/{thread_id}/review", json={"decision": "approve"})
        assert again.status_code == 409


def test_unknown_report_is_404():
    with client() as c:
        assert c.get(f"/reports/{UNKNOWN}").status_code == 404
        resp = c.post(f"/reports/{UNKNOWN}/review", json={"decision": "approve"})
        assert resp.status_code == 404


def test_malformed_report_id_is_422():
    with client() as c:
        assert c.get("/reports/not-a-uuid").status_code == 422


def test_blank_report_is_422():
    with client() as c:
        assert c.post("/reports", json={"text": "   "}).status_code == 422


def test_triage_model_failure_is_502():
    with client(triage_replies=[]) as c:  # no replies: the model call fails
        resp = c.post("/reports", json={"text": "x"})
    assert resp.status_code == 502
