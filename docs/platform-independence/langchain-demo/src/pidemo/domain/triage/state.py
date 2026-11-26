"""Triage data types.

Graph state holds only plain values (str, dict) so any checkpointer can store
and reload it without registering application classes for deserialization.
Pydantic models validate data at the edges (model output, review input).
"""

from typing import Literal, Self, TypedDict

from pydantic import BaseModel, Field, model_validator

Category = Literal["health", "education", "protection", "wash", "other"]
Urgency = Literal["low", "high"]
Status = Literal["awaiting_review", "completed", "rejected", "incomplete"]


class Classification(BaseModel):
    """Triage classification of a field report.

    Field order matters: models that fill a schema in order (e.g. Ollama's
    constrained decoding) name the language reliably only when asked first.
    """

    language: str = Field(description="Language the report is written in.")
    category: Category = Field(
        description=(
            "Main topic: health, education, protection (violence, abuse, "
            "exploitation, missing or unaccompanied children), wash (water, "
            "sanitation, hygiene), or other."
        )
    )
    urgency: Urgency = Field(
        description=(
            "high if a child or anyone else may be at risk of harm or needs "
            "immediate action; otherwise low."
        )
    )


class ReviewDecision(BaseModel):
    decision: Literal["approve", "edit", "reject"]
    edited_text: str | None = None

    @model_validator(mode="after")
    def _edit_needs_text(self) -> Self:
        if self.decision == "edit" and not (self.edited_text or "").strip():
            raise ValueError("edited_text is required when decision is 'edit'")
        return self


class TriageState(TypedDict, total=False):
    report: str
    classification: dict  # Classification.model_dump()
    draft: str
    review: dict  # ReviewDecision.model_dump()
    status: Status
    final_text: str | None
