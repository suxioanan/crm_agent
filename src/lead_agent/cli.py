from __future__ import annotations

import json
import time
from pathlib import Path

import typer
import uvicorn
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from lead_agent.api import create_app
from lead_agent.repository import AgentRepository
from lead_agent.settings import RuntimeSettings
from lead_agent.service import AgentService
from lead_agent.llm import configured_extraction_provider, create_model_provider

app = typer.Typer(help="Local lead discovery agent PoC")


class ModelCheckResponse(BaseModel):
    reply: str

DEFAULT_PROFILE = {
    "industry": ["制造业", "物流"],
    "regions": ["上海", "江苏"],
    "excluded_industries": [],
    "required_fields": ["company_name", "source_url"],
}


@app.command()
def serve(
    db: Path | None = typer.Option(None, help="Business database path"),
    checkpoint: Path | None = typer.Option(None, help="LangGraph checkpoint path"),
    host: str | None = typer.Option(None),
    port: int | None = typer.Option(None, min=1, max=65535),
) -> None:
    settings = RuntimeSettings.from_env()
    uvicorn.run(
        create_app(
            db or settings.db_path,
            checkpoint or settings.checkpoint_path,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        ),
        host=host or settings.host,
        port=port or settings.port,
    )


@app.command("model-check")
def model_check() -> None:
    settings = RuntimeSettings.from_env()
    provider = create_model_provider(settings)
    result = provider.generate_structured(
        system_prompt="Respond with a short connectivity confirmation.",
        user_prompt="Return {\"reply\": \"ok\"}.",
        response_model=ModelCheckResponse,
    )
    print(
        json.dumps(
            {
                "provider": provider.provider_name,
                "model": provider.model_name,
                "reply": result.reply,
            }
        )
    )


@app.command()
def demo(
    db: Path | None = typer.Option(None),
    checkpoint: Path | None = typer.Option(None),
) -> None:
    settings = RuntimeSettings.from_env()
    db = db or settings.db_path
    checkpoint = checkpoint or settings.checkpoint_path
    db.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    repository = AgentRepository(db)
    with SqliteSaver.from_conn_string(str(checkpoint)) as checkpointer:
        service = AgentService(
            repository,
            checkpointer,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        )
        task = service.create_task("demo-tenant", DEFAULT_PROFILE)
        items = service.list_review_items(task["task_id"], "demo-tenant")
        if items:
            service.submit_review(
                item_id=items[0]["item_id"],
                tenant_id="demo-tenant",
                reviewer_id="demo-reviewer",
                decision="approved",
                comment="PoC demo approval",
                expected_version=items[0]["version"],
                idempotency_key=f"demo-review-{task['task_id']}",
                crm_action="create_or_update",
            )
            service.process_crm_commands(item_id=items[0]["item_id"])
            items = service.list_review_items(task["task_id"], "demo-tenant")
        print(
            json.dumps(
                {"task": repository.get_task(task["task_id"]), "review_items": items},
                ensure_ascii=False,
                indent=2,
            )
        )


@app.command()
def worker(
    db: Path | None = typer.Option(None),
    checkpoint: Path | None = typer.Option(None),
    once: bool = typer.Option(False, help="Process available jobs and exit"),
    poll_seconds: float | None = typer.Option(None, min=0.1),
) -> None:
    settings = RuntimeSettings.from_env()
    db = db or settings.db_path
    checkpoint = checkpoint or settings.checkpoint_path
    poll_seconds = poll_seconds or settings.worker_poll_seconds
    db.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    repository = AgentRepository(db)
    with SqliteSaver.from_conn_string(str(checkpoint)) as checkpointer:
        service = AgentService(
            repository,
            checkpointer,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        )
        while True:
            results = service.drain_task_queue(limit=100)
            crm_processed = service.drain_crm_commands(limit=100)
            for result in results:
                print(json.dumps(result, ensure_ascii=False))
            if once:
                return
            if not results and not crm_processed:
                time.sleep(poll_seconds)


if __name__ == "__main__":
    app()
