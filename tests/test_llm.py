from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from lead_agent.llm import (
    ChatGPTProvider,
    DeepSeekProvider,
    ModelProviderError,
    create_model_provider,
)
from lead_agent.settings import RuntimeSettings


# 模拟调用方要求返回的最小响应 DTO。
class Reply(BaseModel):
    # 验证模型输出是否包含指定字符串字段。
    reply: str


# 模拟 LangChain 聊天客户端，保留调用配置与消息供断言。
class StubChatModel:
    # 保存预设响应，调用前清空本次观测字段。
    def __init__(self, value):
        # 测试指定的响应值，可用于构造合法或异常输出。
        self.value = value
        # 最近一次指定的结构化响应类型。
        self.schema = None
        # 最近一次选择的模型输出模式。
        self.method = None
        # 最后一次收到的系统消息与用户消息。
        self.messages = None

    # 记录调用约定并返回一个可执行对象，模拟 LangChain 的两阶段调用。
    def with_structured_output(self, schema, *, method, include_raw=False):
        # 保存调用方要求的响应结构，供校验类型传递。
        self.schema = schema
        # 保存当前输出模式，供检查是否使用 JSON 模式。
        self.method = method

        # 模拟真正执行推理，按 include_raw 决定是否附加原始用量信息。
        def respond(messages):
            # 留存传给模型的消息内容，便于核对提示词。
            self.messages = messages
            if include_raw:
                return {
                    "raw": AIMessage(
                        content="{}",
                        usage_metadata={
                            "input_tokens": 12,
                            "output_tokens": 7,
                            "total_tokens": 19,
                        },
                    ),
                    "parsed": self.value,
                    "parsing_error": None,
                }
            return self.value

        return RunnableLambda(respond)


# 验证适配器使用正确的响应类型、输出模式和消息结构。
@pytest.mark.parametrize(
    ("provider_type", "provider_name"),
    [(DeepSeekProvider, "DeepSeek"), (ChatGPTProvider, "ChatGPT")],
)
def test_provider_uses_langchain_structured_output_contract(
    provider_type, provider_name
):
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


# 验证无法满足目标结构的响应被转换为模型异常。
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


# 验证从原始消息中提取输入与输出令牌数。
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


# 验证工厂按配置选择供应商并检查对应的访问密钥。
def test_model_factory_selects_provider_and_requires_its_key():
    settings = RuntimeSettings(model_provider="deepseek", model_api_key="secret")

    assert isinstance(create_model_provider(settings), DeepSeekProvider)
    with pytest.raises(ValueError, match="API key is required"):
        create_model_provider(RuntimeSettings(model_provider="chatgpt"))


def test_qwen_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.local").write_text(
        "LEAD_AGENT_MODEL_PROVIDER=qwen\nLEAD_AGENT_MODEL=local-demo\nLEAD_AGENT_MODEL_BASE_URL=http://127.0.0.1:12345/v1\nQWEN_API_KEY=placeholder\nLEAD_AGENT_LLM_EXTRACTION_ENABLED=true\n"
    )
    for k in [
        "LEAD_AGENT_MODEL_PROVIDER",
        "LEAD_AGENT_MODEL",
        "LEAD_AGENT_MODEL_BASE_URL",
        "QWEN_API_KEY",
        "LEAD_AGENT_LLM_EXTRACTION_ENABLED",
    ]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "not-the-qwen-key")
    settings = RuntimeSettings.from_env(read_storage=False)
    assert settings.model_api_key == "placeholder" and settings.llm_extraction_enabled
    assert "placeholder" not in repr(settings)
    assert create_model_provider(settings).provider_name == "Qwen"
    monkeypatch.setenv("QWEN_API_KEY", "process-key")
    assert RuntimeSettings.from_env(read_storage=False).model_api_key == "process-key"
    monkeypatch.setenv("LEAD_AGENT_MODEL_BASE_URL", "")
    with pytest.raises(ValueError, match="BASE_URL"):
        create_model_provider(RuntimeSettings.from_env(read_storage=False))


def test_debug_exchange_preserves_unmodified_messages_and_content():
    model = StubChatModel(Reply(reply="ok"))
    provider = DeepSeekProvider(api_key="test-secret", chat_model=model)
    result = provider.generate_structured_with_usage(
        system_prompt="仅核实原话", user_prompt="测试" * 4100, response_model=Reply
    )
    assert result.exchange == dict(
        system=model.messages[0].content, user=model.messages[1].content, response="{}"
    )
    assert len(result.exchange["user"]) > 8000
    assert result.output.reply == "ok"
    assert "test-secret" not in str(result.exchange)
