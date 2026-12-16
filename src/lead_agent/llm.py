from __future__ import annotations

import json
from dataclasses import dataclass
from time import perf_counter
from typing import Protocol, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

# 泛型返回类型，类似 Java 的 <T extends BaseModel>，由调用方指定响应 DTO。
T = TypeVar("T", bound=BaseModel)


# 封装请求或解析失败，调用方可统一捕获供应商相关异常。
class ModelProviderError(RuntimeError):
    """Raised when a model request fails or returns invalid structured data."""


# 请求已经返回，但内容无法通过结构化校验。
class ModelOutputInvalid(ModelProviderError):
    """Raised when a completed model response fails structured validation."""


# 本任务已用完调用额度，Worker 应停止本次任务。
class ModelCallLimitExceeded(RuntimeError):
    """Raised when a task has exhausted its configured model-call budget."""


# 单次推理的用量和耗时快照，供计费统计与评测使用。
@dataclass(frozen=True)
class ModelUsage:
    # 输入令牌数，None 表示供应商未报告用量。
    input_tokens: int | None = None
    # 生成令牌数，未知时保留 None，避免按零消耗统计。
    output_tokens: int | None = None
    # 本次调用耗时，单位为毫秒。
    duration_ms: float = 0


# 带用量的泛型响应，类似 record StructuredGeneration<T>(T output, ModelUsage usage)。
@dataclass(frozen=True)
class StructuredGeneration[T]:
    # 已通过响应类型校验的业务对象。
    output: T
    # 与本次响应配对的资源消耗记录。
    usage: ModelUsage
    exchange: dict | None = None


# 模型调用接口。Python Protocol 按成员签名匹配，实现类可以省略显式继承。
class ModelProvider(Protocol):
    # 供应商标识，用于区分同一接口后的不同服务。
    provider_name: str
    # 实际选用的模型名称，便于定位推理结果。
    model_name: str

    # 传入系统指令、用户内容和目标类型，只返回解析后的业务对象。
    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T: ...

    # 与普通抽取使用相同输入，额外返回耗时与令牌用量。
    def generate_structured_with_usage(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> StructuredGeneration[T]: ...


# JSON 模式把响应约束附在用户消息尾部，工作台同步展示这部分内容。
def structured_prompt(user_prompt: str, response_model: type[BaseModel]) -> str:
    return (
        f"{user_prompt}\n\nReturn a valid json object matching the following response schema:\n"
        f"{json.dumps(response_model.model_json_schema(), ensure_ascii=False)}"
    )


# 适配 OpenAI 兼容协议，集中处理 LangChain 消息构造、结果校验和异常转换。
class OpenAICompatibleProvider:
    """LangChain ChatModel adapter for OpenAI-compatible chat APIs."""

    # 初始化模型客户端。测试可注入替代 ChatModel，常规调用按密钥和端点创建客户端。
    def __init__(
        self,
        *,
        provider_name: str,
        api_key: str,
        model_name: str,
        base_url: str,
        timeout_seconds: float = 60,
        max_output_tokens: int = 2048,
        chat_model: BaseChatModel | None = None,
    ) -> None:
        if not api_key and chat_model is None:
            raise ValueError(f"{provider_name} API key is required")
        # 当前适配器对应的供应商标识。
        self.provider_name = provider_name
        # 本实例发送请求时选用的模型。
        self.model_name = model_name
        # 复用的 LangChain 客户端，前导下划线表示约定为类内部使用。
        self._chat_model = chat_model or ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            temperature=0,
            max_retries=0,  # 工作流负责重试，每次实际调用单独记账。
            max_tokens=max_output_tokens,
        )

    def for_workroom(self):
        """仅调整本次作战室结构化推理，不改变共享客户端或其他 Agent 的参数。"""
        if self.provider_name != "Qwen" or not isinstance(self._chat_model, ChatOpenAI):
            return self
        from copy import copy

        scoped = copy(self)
        scoped._chat_model = self._chat_model.model_copy(
            update={
                "extra_body": {
                    **(self._chat_model.extra_body or {}),
                    "chat_template_kwargs": {"enable_thinking": False},
                },
            }
        )
        return scoped

    # 委托带用量的方法执行，只取 output 返回给无需统计的调用方。
    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        return self.generate_structured_with_usage(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=response_model,
        ).output

    # 将目标类型的 JSON Schema 放入提示词，以 JSON 模式请求模型，再校验结果并提取用量。
    def generate_structured_with_usage(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> StructuredGeneration[T]:
        started = perf_counter()
        measured = None
        exchange = dict(
            system=system_prompt,
            user=structured_prompt(user_prompt, response_model),
            response=None,
        )
        try:
            structured_model = self._chat_model.with_structured_output(
                response_model,
                method="json_mode",
                include_raw=True,
            )
            response = structured_model.invoke(
                [
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=exchange["user"]),
                ]
            )
            # 即使模型输出不符合 Schema，已消耗的 Token 也应计入账单。
            raw = response.get("raw") if isinstance(response, dict) else None
            exchange["response"] = getattr(raw, "content", None)
            usage = getattr(raw, "usage_metadata", None) or {}
            tokens = (getattr(raw, "response_metadata", None) or {}).get(
                "token_usage"
            ) or {}
            measured = ModelUsage(
                input_tokens=usage.get("input_tokens", tokens.get("prompt_tokens")),
                output_tokens=usage.get(
                    "output_tokens", tokens.get("completion_tokens")
                ),
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )
            if not isinstance(response, dict) or response.get("parsing_error"):
                raise ValueError("structured response could not be parsed")
            parsed = response_model.model_validate(response.get("parsed"))
            return StructuredGeneration(
                output=parsed, usage=measured, exchange=exchange
            )
        except Exception as exc:
            error_type = (
                ModelOutputInvalid
                if isinstance(exc, (ValueError, TypeError))
                else ModelProviderError
            )
            error = error_type(
                f"{self.provider_name} structured generation failed ({type(exc).__name__})"
            )
            error.status_code = getattr(exc, "status_code", None)
            error.exchange = exchange
            error.usage = measured
            raise error from None


# 使用 DeepSeek 默认配置的兼容协议适配器。
class DeepSeekProvider(OpenAICompatibleProvider):
    # 把 DeepSeek 的服务地址、模型和请求限制交给父类初始化。
    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "deepseek-chat",
        base_url: str = "https://api.deepseek.com/v1",
        timeout_seconds: float = 60,
        max_output_tokens: int = 2048,
        chat_model: BaseChatModel | None = None,
    ) -> None:
        super().__init__(
            provider_name="DeepSeek",
            api_key=api_key,
            model_name=model_name,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            chat_model=chat_model,
        )


# 使用 OpenAI 配置的聊天模型适配器。
class ChatGPTProvider(OpenAICompatibleProvider):
    # 组装 ChatGPT 的默认参数，复用父类的请求逻辑。
    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 60,
        max_output_tokens: int = 2048,
        chat_model: BaseChatModel | None = None,
    ) -> None:
        super().__init__(
            provider_name="ChatGPT",
            api_key=api_key,
            model_name=model_name,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            max_output_tokens=max_output_tokens,
            chat_model=chat_model,
        )


# 根据运行配置选择供应商实现，类似按配置创建 Bean 的工厂方法。
def create_model_provider(settings) -> ModelProvider:
    if settings.model_provider == "qwen":
        if not settings.model_name or not settings.model_base_url:
            raise ValueError(
                "Qwen requires LEAD_AGENT_MODEL and LEAD_AGENT_MODEL_BASE_URL"
            )
        return OpenAICompatibleProvider(
            provider_name="Qwen",
            api_key=settings.model_api_key or "",
            model_name=settings.model_name,
            base_url=settings.model_base_url,
            timeout_seconds=settings.model_timeout_seconds,
            max_output_tokens=settings.model_max_output_tokens,
        )
    if settings.model_provider == "deepseek":
        return DeepSeekProvider(
            api_key=settings.model_api_key or "",
            model_name=settings.model_name or "deepseek-chat",
            base_url=settings.model_base_url or "https://api.deepseek.com/v1",
            timeout_seconds=settings.model_timeout_seconds,
            max_output_tokens=settings.model_max_output_tokens,
        )
    if settings.model_provider == "chatgpt":
        return ChatGPTProvider(
            api_key=settings.model_api_key or "",
            model_name=settings.model_name or "gpt-4o-mini",
            base_url=settings.model_base_url or "https://api.openai.com/v1",
            timeout_seconds=settings.model_timeout_seconds,
            max_output_tokens=settings.model_max_output_tokens,
        )
    raise ValueError(f"unsupported model provider: {settings.model_provider}")


# 按抽取开关决定是否构建模型，关闭时返回 None，工作流直接使用来源数据。
def configured_extraction_provider(settings) -> ModelProvider | None:
    if not settings.llm_extraction_enabled:
        return None
    return create_model_provider(settings)
