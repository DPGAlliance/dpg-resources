"""Triage workflow as a LangGraph state graph.

Depends only on langchain-core and the open-source langgraph library. The
chat model and the checkpointer (state persistence) are injected, so neither
the model provider nor the storage backend is known here.

    START -> classify -> (low)  summarize ----------------------------> finalize -> END
                      -> (high) draft_escalation -> human_review -> finalize -> END
"""

from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from pidemo.domain.triage.state import Classification, TriageState

# The field definitions are spelled out in the prompt, not only in the schema.
# Some providers (e.g. Ollama) use the schema only to constrain the output
# format and never show its descriptions to the model.
CLASSIFY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            (
                "You triage field reports for a child-focused humanitarian "
                "organization. Classify the report.\n"
                "category, one of:\n"
                "- protection: violence, abuse, exploitation, missing, "
                "separated or unaccompanied children\n"
                "- health: illness, injury, disease, nutrition, clinics\n"
                "- education: schools, teachers, learning\n"
                "- wash: water, sanitation, hygiene\n"
                "- other: anything else\n"
                "urgency, one of:\n"
                "- high: a child or anyone else may be at risk of harm, or "
                "immediate action is needed\n"
                "- low: everything else\n"
                "language: the name of the language the report is written "
                "in, for example English, French or Spanish."
            ),
        ),
        ("human", "{report}"),
    ]
)

SUMMARY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            (
                "Summarize the field report in at most 2 sentences, in English. "
                "Reply with the summary only."
            ),
        ),
        ("human", "{report}"),
    ]
)

ESCALATION_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            (
                "Write a short escalation note in English for a case officer. "
                "First summarize the situation in at most 3 sentences. Then "
                "add a line starting with 'Recommended action:' and one "
                "concrete next step. Use only facts stated in the report. Do "
                "not add details, assumptions or status updates that the "
                "report does not contain."
            ),
        ),
        ("human", "Category: {category}\n\nReport:\n{report}"),
    ]
)


def build_graph(
    model: BaseChatModel, checkpointer: BaseCheckpointSaver
) -> CompiledStateGraph:
    classifier = CLASSIFY_PROMPT | model.with_structured_output(Classification)
    summarizer = SUMMARY_PROMPT | model | StrOutputParser()
    escalator = ESCALATION_PROMPT | model | StrOutputParser()

    async def classify(state: TriageState) -> TriageState:
        result = await classifier.ainvoke({"report": state["report"]})
        return {"classification": Classification.model_validate(result).model_dump()}

    def route(state: TriageState) -> Literal["summarize", "draft_escalation"]:
        if state["classification"]["urgency"] == "high":
            return "draft_escalation"
        return "summarize"

    async def summarize(state: TriageState) -> TriageState:
        text = await summarizer.ainvoke({"report": state["report"]})
        return {"draft": text.strip()}

    async def draft_escalation(state: TriageState) -> TriageState:
        text = await escalator.ainvoke(
            {
                "report": state["report"],
                "category": state["classification"]["category"],
            }
        )
        return {"draft": text.strip()}

    def human_review(state: TriageState) -> TriageState:
        # Pauses the run until resumed with Command(resume=<ReviewDecision dict>).
        # The node re-runs from the top on resume, so nothing before
        # interrupt() may have side effects.
        decision = interrupt(
            {"draft": state["draft"], "classification": state["classification"]}
        )
        return {"review": decision}

    def finalize(state: TriageState) -> TriageState:
        review = state.get("review")
        if review is None or review["decision"] == "approve":
            return {"status": "completed", "final_text": state["draft"]}
        if review["decision"] == "edit":
            return {"status": "completed", "final_text": review["edited_text"]}
        return {"status": "rejected", "final_text": None}

    graph = StateGraph(TriageState)
    graph.add_node("classify", classify)
    graph.add_node("summarize", summarize)
    graph.add_node("draft_escalation", draft_escalation)
    graph.add_node("human_review", human_review)
    graph.add_node("finalize", finalize)

    graph.add_edge(START, "classify")
    graph.add_conditional_edges("classify", route)
    graph.add_edge("summarize", "finalize")
    graph.add_edge("draft_escalation", "human_review")
    graph.add_edge("human_review", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer, name="triage")
