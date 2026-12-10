from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv


@dataclass(frozen=True)
class RuntimeSettings:
    db_path: Path = Path("build/data/lead-agent.sqlite")
    checkpoint_path: Path = Path("build/data/checkpoints.sqlite")
    host: str = "127.0.0.1"
    port: int = 8000
    worker_poll_seconds: float = 2.0
    model_provider: Literal["deepseek", "chatgpt"] = "deepseek"
    model_name: str | None = None
    model_base_url: str | None = None
    model_api_key: str | None = field(default=None, repr=False)
    model_timeout_seconds: float = 60.0
    model_max_calls_per_task: int = 50
    model_max_output_tokens: int = 2048
    task_max_execution_seconds: int = 300
    llm_extraction_enabled: bool = False

    @classmethod
    def from_env(cls) -> "RuntimeSettings":
        load_dotenv()
        port = int(os.getenv("LEAD_AGENT_PORT", "8000"))
        poll_seconds = float(os.getenv("LEAD_AGENT_WORKER_POLL_SECONDS", "2.0"))
        provider = os.getenv("LEAD_AGENT_MODEL_PROVIDER", "deepseek").lower()
        if provider not in {"deepseek", "chatgpt"}:
            raise ValueError("LEAD_AGENT_MODEL_PROVIDER must be deepseek or chatgpt")
        timeout = float(os.getenv("LEAD_AGENT_MODEL_TIMEOUT_SECONDS", "60"))
        max_calls = int(os.getenv("LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK", "50"))
        max_output_tokens = int(os.getenv("LEAD_AGENT_MODEL_MAX_OUTPUT_TOKENS", "2048"))
        task_max_execution_seconds = int(os.getenv("LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS", "300"))
        if not 1 <= port <= 65535:
            raise ValueError("LEAD_AGENT_PORT must be between 1 and 65535")
        if poll_seconds < 0.1:
            raise ValueError("LEAD_AGENT_WORKER_POLL_SECONDS must be at least 0.1")
        if timeout <= 0:
            raise ValueError("LEAD_AGENT_MODEL_TIMEOUT_SECONDS must be positive")
        if not 1 <= max_calls <= 50:
            raise ValueError("LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK must be between 1 and 50")
        if not 1 <= max_output_tokens <= 8192:
            raise ValueError("LEAD_AGENT_MODEL_MAX_OUTPUT_TOKENS must be between 1 and 8192")
        if not 1 <= task_max_execution_seconds <= 86400:
            raise ValueError("LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS must be between 1 and 86400")
        provider_key = "DEEPSEEK_API_KEY" if provider == "deepseek" else "OPENAI_API_KEY"
        return cls(
            db_path=Path(os.getenv("LEAD_AGENT_DB_PATH", "build/data/lead-agent.sqlite")),
            checkpoint_path=Path(
                os.getenv("LEAD_AGENT_CHECKPOINT_PATH", "build/data/checkpoints.sqlite")
            ),
            host=os.getenv("LEAD_AGENT_HOST", "127.0.0.1"),
            port=port,
            worker_poll_seconds=poll_seconds,
            model_provider=provider,  # type: ignore[arg-type]
            model_name=os.getenv("LEAD_AGENT_MODEL") or None,
            model_base_url=os.getenv("LEAD_AGENT_MODEL_BASE_URL") or None,
            model_api_key=os.getenv(provider_key) or None,
            model_timeout_seconds=timeout,
            model_max_calls_per_task=max_calls,
            model_max_output_tokens=max_output_tokens,
            task_max_execution_seconds=task_max_execution_seconds,
            llm_extraction_enabled=os.getenv(
                "LEAD_AGENT_LLM_EXTRACTION_ENABLED", "false"
            ).lower() in {"1", "true", "yes", "on"},
        )
