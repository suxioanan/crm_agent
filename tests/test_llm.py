from __future__ import annotations

import pytest
from langchain_core.runnables import RunnableLambda
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from lead_agent.llm import (
    ChatGPTProvider,
    DeepSeekProvider,
    ModelProviderError,
    create_model_provider,
)
from lead_agent.settings import RuntimeSettings


class Reply(BaseModel):
    reply: str


class StubChatModel:
    def __init__(self, value):
        self.value = value
        self.schema = None
        self.method = None
        self.messages = None

    def with_structured_output(self, schema, *, method, include_raw=False):
        self.schema = schema
        self.method = method
        def respond(messages):
            self.messages = messages
            if include_raw:
                return {
                    "raw": AIMessage(
                        content="{}",
                        usage_metadata={"input_tokens": 12, "output_tokens": 7, "total_tokens": 19},
                    ),
                    "parsed": self.value,
                    "parsing_error": None,
                }
            return self.value

        return RunnableLambda(respond)


@pytest.mark.parametrize(
    ("provider_type", "provider_name"),
    [(DeepSeekProvider, "DeepSeek"), (ChatGPTProvider, "ChatGPT")],
)
def test_provider_uses_langchain_structured_output_contract(provider_type, provider_name):
    model = StubChatModel(Reply(reply="ok"))
    provider = provider_type(api_key="test-secret", chat_model=model)

    result = provider.generate_structured(
        system_prompt="Be concise",
        user_prompt="Check connectivity",
        response_model=Reply,
    )

    assert result == Reply(reply="ok")
    assert provider.provider_name == provider_name
    assert model.schema is Reply
    assert model.method == "json_mode"
    assert model.messages
    assert '"reply"' in model.messages[1].content
    assert "valid json object" in model.messages[1].content


def test_invalid_model_output_is_rejected():
    provider = DeepSeekProvider(
        api_key="test-secret",
        chat_model=StubChatModel({"unexpected": True}),
    )

    with pytest.raises(ModelProviderError, match="structured generation failed"):
        provider.generate_structured(
            system_prompt="",
            user_prompt="",
            response_model=Reply,
        )


def test_structured_generation_reports_token_usage():
    provider = DeepSeekProvider(
        api_key="test-secret",
        chat_model=StubChatModel(Reply(reply="ok")),
    )

    result = provider.generate_structured_with_usage(
        system_prompt="Be concise",
        user_prompt="Check connectivity",
        response_model=Reply,
    )

    assert result.output == Reply(reply="ok")
    assert result.usage.input_tokens == 12
    assert result.usage.output_tokens == 7
    assert result.usage.duration_ms >= 0


def test_model_factory_selects_provider_and_requires_its_key():
    settings = RuntimeSettings(model_provider="deepseek", model_api_key="secret")

    assert isinstance(create_model_provider(settings), DeepSeekProvider)
    with pytest.raises(ValueError, match="API key is required"):
        create_model_provider(RuntimeSettings(model_provider="chatgpt"))
