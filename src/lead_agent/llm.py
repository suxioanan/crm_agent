from __future__ import annotations

import json
from dataclasses import dataclass
from time import perf_counter
from typing import Protocol, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel


T = TypeVar("T", bound=BaseModel)


class ModelProviderError(RuntimeError):
    """Raised when a model request fails or returns invalid structured data."""


class ModelOutputInvalid(ModelProviderError):
    """Raised when a completed model response fails structured validation."""


class ModelCallLimitExceeded(RuntimeError):
    """Raised when a task has exhausted its configured model-call budget."""


@dataclass(frozen=True)
class ModelUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: float = 0


@dataclass(frozen=True)
class StructuredGeneration[T]:
    output: T
    usage: ModelUsage


class ModelProvider(Protocol):
    provider_name: str
    model_name: str

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T: ...

    def generate_structured_with_usage(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> StructuredGeneration[T]: ...


class OpenAICompatibleProvider:
    """LangChain ChatModel adapter for OpenAI-compatible chat APIs."""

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
        self.provider_name = provider_name
        self.model_name = model_name
        self._chat_model = chat_model or ChatOpenAI(
            model=model_name,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout_seconds,
            temperature=0,
            max_tokens=max_output_tokens,
        )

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

    def generate_structured_with_usage(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> StructuredGeneration[T]:
        started = perf_counter()
        try:
            structured_model = self._chat_model.with_structured_output(
                response_model,
                method="json_mode",
                include_raw=True,
            )
            response = structured_model.invoke(
                [
                    SystemMessage(content=system_prompt),
                    HumanMessage(
                        content=(
                            f"{user_prompt}\n\nReturn a valid json object matching the "
                            "following response schema:\n"
                            f"{json.dumps(response_model.model_json_schema(), ensure_ascii=False)}"
                        )
                    ),
                ]
            )
            if not isinstance(response, dict) or response.get("parsing_error"):
                raise ValueError("structured response could not be parsed")
            result = response.get("parsed")
            if isinstance(result, response_model):
                parsed = result
            else:
                parsed = response_model.model_validate(result)
            raw = response.get("raw")
            usage = getattr(raw, "usage_metadata", None) or {}
            response_metadata = getattr(raw, "response_metadata", None) or {}
            token_usage = response_metadata.get("token_usage", {})
            return StructuredGeneration(
                output=parsed,
                usage=ModelUsage(
                    input_tokens=usage.get("input_tokens", token_usage.get("prompt_tokens")),
                    output_tokens=usage.get("output_tokens", token_usage.get("completion_tokens")),
                    duration_ms=round((perf_counter() - started) * 1000, 2),
                ),
            )
        except Exception as exc:
            error_type = ModelOutputInvalid if isinstance(exc, (ValueError, TypeError)) else ModelProviderError
            raise error_type(
                f"{self.provider_name} structured generation failed ({type(exc).__name__})"
            ) from None


class DeepSeekProvider(OpenAICompatibleProvider):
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


class ChatGPTProvider(OpenAICompatibleProvider):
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


def create_model_provider(settings) -> ModelProvider:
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


def configured_extraction_provider(settings) -> ModelProvider | None:
    if not settings.llm_extraction_enabled:
        return None
    return create_model_provider(settings)
