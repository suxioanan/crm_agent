from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from uuid import uuid4

import typer
import uvicorn
from pydantic import BaseModel

from lead_agent.api import create_app
from lead_agent.database import open_checkpointer
from lead_agent.llm import configured_extraction_provider, create_model_provider
from lead_agent.repository import DEBUG_PREFIX, AgentRepository
from lead_agent.service import AgentService, worker_logger
from lead_agent.settings import RuntimeSettings

# Typer 命令注册入口，@app.command() 把下方函数公开为命令行子命令。
app = typer.Typer(help="Local lead discovery agent PoC")


# 一次性部署命令。即使关闭自动初始化，也可以显式升级业务库与检查点。
@app.command("db-upgrade")
def db_upgrade():
    from dataclasses import replace

    settings = RuntimeSettings.from_env()
    if not settings.is_mock:
        from lead_agent.agents.ppvvcc.adapters.runtime import RunStore

        store = RunStore(
            settings.storage()[0], replace(settings.db_options, auto_init=True)
        )
        with store.saver():
            pass
        store.engine.dispose()
        typer.echo("Production inference_run and checkpoints ready")
        return
    db, checkpoint = settings.storage()
    repo = AgentRepository(db, replace(settings.db_options, auto_init=True))
    try:
        with open_checkpointer(checkpoint, repo.engine):
            typer.echo(f"{repo.engine.name}: business schema and checkpoints upgraded")
    finally:
        repo.engine.dispose()


# 兼容旧入口，复用同一个 API。仍需单独启动 Worker。
@app.command()
def workbench(port: int | None = typer.Option(None, min=1, max=65535)):
    if not RuntimeSettings.from_env().is_mock:
        raise typer.BadParameter("workbench 仅限 IS_MOCK=true")
    serve(db=None, checkpoint=None, host="127.0.0.1", port=port)


# 使用实际编译图导出 Mermaid，在临时目录中建空库，不会运行工作流或访问已配置的服务端。
@app.command("graph")
def export_graph(
    output: Path = typer.Option(Path("docs/lead-discovery.md"), "--output", "-o"),
):
    from tempfile import TemporaryDirectory

    from lead_agent.agents.lead_discovery.graph import build_discovery_graph

    with TemporaryDirectory() as tmp:
        repository = AgentRepository(Path(tmp) / "diagram.sqlite")
        graph = build_discovery_graph(repository, None)
        structure = graph.get_graph()
        diagram = structure.draw_mermaid()
        repository.engine.dispose()
    if output.suffix.lower() == ".html":
        from lead_agent.agents.lead_discovery.diagram import render_html

        diagram = render_html(structure, diagram)
    elif output.suffix.lower() == ".md":
        diagram = (
            "# 企业线索发现工作流\n\n"
            "由 `lead-agent graph` 从运行图生成。虚线代表条件跳转，指向结束的捷径表示任务取消。\n\n"
            "依次校验画像、搜索企业、提取事实、匹配画像、规则评分、保存审核项、等待人工审核。"
            "只有 extract 在配置启用时调用模型。没有候选时 human_review 直接返回。\n\n"
            "```mermaid\n" + diagram.rstrip() + "\n```\n"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(diagram, encoding="utf-8")
    typer.echo(str(output.resolve()))


# 模型连通性检查使用的最小响应 DTO。
class ModelCheckResponse(BaseModel):
    # 读取模型回复，验证返回值能否解析成约定字段。
    reply: str


# 演示任务的默认画像，供本地运行示例使用。
DEFAULT_PROFILE = {
    "industry": ["制造业", "物流"],
    "regions": ["上海", "江苏"],
    "excluded_industries": [],
    "required_fields": ["company_name", "source_url"],
}


# 读取监听地址及存储配置，通过 Uvicorn 启动 FastAPI，后台消费由 worker 命令负责。
@app.command()
def serve(
    db: Path | None = typer.Option(None, help="Business database path"),
    checkpoint: Path | None = typer.Option(None, help="LangGraph checkpoint path"),
    host: str | None = typer.Option(None),
    port: int | None = typer.Option(None, min=1, max=65535),
) -> None:
    settings = RuntimeSettings.from_env()
    if not settings.is_mock:
        from lead_agent.agents.ppvvcc.adapters.runtime import create_runtime

        if checkpoint is not None:
            raise typer.BadParameter("production 使用独立执行队列，不使用调试检查点")
        uvicorn.run(
            create_runtime(settings, db),
            host=host or settings.host,
            port=port or settings.port,
        )
        return
    uvicorn.run(
        create_app(
            *settings.storage(db, checkpoint),
            db_options=settings.db_options,
            workbench_tenant=settings.workbench_tenant,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        ),
        host=host or settings.host,
        port=port or settings.port,
    )


# 按当前配置实际请求模型，验证密钥、接口和结构化返回值。
@app.command("model-check")
def model_check() -> None:
    settings = RuntimeSettings.from_env()
    provider = create_model_provider(settings)
    result = provider.generate_structured(
        system_prompt="Respond with a short connectivity confirmation.",
        user_prompt='Return {"reply": "ok"}.',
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


# 命令行演示也提交到共享队列，不在 CLI 进程执行图或代替用户审核。
@app.command()
def demo(
    db: Path | None = typer.Option(None),
    checkpoint: Path | None = typer.Option(None),
) -> None:
    settings = RuntimeSettings.from_env()
    if not settings.is_mock:
        raise typer.BadParameter("demo 仅限 IS_MOCK=true")
    db, checkpoint = settings.storage(db, checkpoint)
    repository = AgentRepository(db, settings.db_options)
    with open_checkpointer(
        checkpoint, repository.engine, settings.db_options.auto_init
    ) as checkpointer:
        service = AgentService(
            repository,
            checkpointer,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        )
        task, _ = service.enqueue_task(
            DEBUG_PREFIX + str(uuid4()),
            DEFAULT_PROFILE,
            str(uuid4()),
            debug_owner=settings.workbench_tenant,
            use_model=False,
            operator_id="cli-demo",
        )
        typer.echo(json.dumps({"task_id": task["task_id"], "status": task["status"]}))


# 轮询任务和 CRM 命令两个队列，空闲时休眠，指定 once 时只执行一轮。
@app.command()
def worker(
    db: Path | None = typer.Option(None),
    checkpoint: Path | None = typer.Option(None),
    once: bool = typer.Option(False, help="Process available jobs and exit"),
    poll_seconds: float | None = typer.Option(None, min=0.1),
) -> None:
    settings = RuntimeSettings.from_env()
    if not settings.is_mock:
        from lead_agent.agents.ppvvcc.adapters.runtime import run_worker

        if checkpoint is not None:
            raise typer.BadParameter("production 不使用调试检查点")
        run_worker(settings, db, once, poll_seconds or settings.worker_poll_seconds)
        return
    db, checkpoint = settings.storage(db, checkpoint)
    poll_seconds = poll_seconds or settings.worker_poll_seconds
    typer.echo("[Worker] 正在连接业务库并检查工作流检查点…", err=True)
    repository = AgentRepository(db, settings.db_options)
    with open_checkpointer(
        checkpoint, repository.engine, settings.db_options.auto_init
    ) as checkpointer:
        service = AgentService(
            repository,
            checkpointer,
            model_provider=configured_extraction_provider(settings),
            model_max_calls_per_task=settings.model_max_calls_per_task,
            task_max_execution_seconds=settings.task_max_execution_seconds,
        )
        # 只启用 Worker 的任务事件，提示写入 stderr，保留 stdout 原有的 JSON 输出。
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
        previous_level = worker_logger.level
        worker_logger.addHandler(handler)
        worker_logger.setLevel(logging.INFO)
        try:
            mode = (
                "单轮执行"
                if once
                else f"空闲时每 {poll_seconds:g} 秒轮询，按 Ctrl+C 停止"
            )
            typer.echo(
                f"[Worker] 已就绪 · 数据库 {repository.engine.name} · {mode}", err=True
            )
            from lead_agent.agents.ppvvcc.adapters.yunke import Inbox

            inbox = Inbox(settings)
            next_notice = 0.0
            while True:
                inbox.poll(worker_logger)
                from lead_agent.flow_jobs import process_one

                studio_count = 0
                while studio_count < (100 if once else 1) and process_one(service):
                    studio_count += 1
                if studio_count:
                    typer.echo(f"[Worker] 图任务已处理 {studio_count} 次", err=True)
                results = service.drain_task_queue(limit=100)
                crm_processed = service.drain_crm_commands(limit=100)
                for result in results:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                if crm_processed:
                    typer.echo(
                        f"[Worker] 本轮处理了 {crm_processed} 条 CRM 命令", err=True
                    )
                if once:
                    typer.echo(
                        f"[Worker] 本轮结束，处理任务 {len(results)} 条，CRM 命令 {crm_processed} 条",
                        err=True,
                    )
                    return
                if studio_count or results or crm_processed:
                    next_notice = 0.0
                    continue
                # 首轮空闲立即提示，后续每分钟报告一次，避免轮询日志刷屏。
                now = time.monotonic()
                if now >= next_notice:
                    typer.echo(
                        f"[{time.strftime('%H:%M:%S')}] [Worker] 轮询正常，正在等待新任务…",
                        err=True,
                    )
                    next_notice = now + 60
                time.sleep(poll_seconds)
        finally:
            worker_logger.removeHandler(handler)
            worker_logger.setLevel(previous_level)
            handler.close()


if __name__ == "__main__":
    app()
