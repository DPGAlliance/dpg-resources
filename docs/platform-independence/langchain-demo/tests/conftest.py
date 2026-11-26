import langsmith
import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from pidemo.config import Settings

USAGE = {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}


class FakeChatModel(GenericFakeChatModel):
    """Scripted replies. Supports with_structured_output: tool binding is a
    no-op and a reply carrying tool_calls is parsed as the structured result."""

    def bind_tools(self, tools, **kwargs):
        return self


def fake_model(*replies: str | AIMessage) -> FakeChatModel:
    return FakeChatModel(
        messages=iter(
            r
            if isinstance(r, AIMessage)
            else AIMessage(content=r, usage_metadata=USAGE)
            for r in replies
        )
    )


def classification(
    urgency: str = "low", category: str = "health", language: str = "English"
) -> AIMessage:
    """A model reply that with_structured_output(Classification) parses."""
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "Classification",
                "args": {
                    "category": category,
                    "urgency": urgency,
                    "language": language,
                },
                "id": "call_1",
            }
        ],
        usage_metadata=USAGE,
    )


def make_settings(**overrides) -> Settings:
    # Ignore any developer .env so tests are hermetic.
    return Settings(_env_file=None, **overrides)


@pytest.fixture(autouse=True)
def reset_langsmith_global():
    yield
    langsmith.configure(enabled=None, client=None)
