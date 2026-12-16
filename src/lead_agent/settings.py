from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from lead_agent.database import Database, DatabaseOptions


# 类似 Spring 的 @ConfigurationProperties。frozen=True 使配置对象创建后不能直接改写字段。
@dataclass(frozen=True)
class RuntimeSettings:
    # 生产模式只向一个受信服务身份开放一个租户的推理接口。
    is_mock: bool = True
    run_tenant: str = ""
    run_token: str = field(default="", repr=False)
    # 服务端连接串可能含口令，禁止在配置对象的默认表示中打印。
    database_url: URL | None = field(default=None, repr=False)
    # API 与 Worker 共用的连接池和建表策略。
    db_options: DatabaseOptions = DatabaseOptions()
    # SQLite 业务库位置，API 和 Worker 需要访问同一份任务数据。
    db_path: Path = Path("build/data/lead-agent.sqlite")
    # LangGraph 检查点文件位置，恢复工作流时需要读取原文件。
    checkpoint_path: Path = Path("build/data/checkpoints.sqlite")
    # HTTP 服务绑定地址，默认仅本机可访问。
    host: str = "127.0.0.1"
    # 工作台只允许监控该业务租户，前端不能自行切换。
    yunke_inbox: str = ""
    workbench_tenant: str = "demo-tenant"
    # HTTP 服务监听端口。
    port: int = 8000
    # 队列空闲时两轮轮询之间的等待秒数。
    worker_poll_seconds: float = 2.0
    # 模型供应商选择，决定客户端实现和读取哪个密钥。
    model_provider: Literal["deepseek", "chatgpt", "qwen"] = "deepseek"
    # 覆盖供应商默认模型名称，None 表示使用默认值。
    model_name: str | None = None
    # 自定义模型接口根地址，允许改接兼容网关。
    model_base_url: str | None = None
    # 模型访问密钥，repr=False 避免在对象的默认字符串表示中展示。
    model_api_key: str | None = field(default=None, repr=False)
    # 单次模型请求的超时时间，单位为秒。
    model_timeout_seconds: float = 60.0
    # 单任务可发起的模型调用次数上限，失败调用也会占用额度。
    model_max_calls_per_task: int = 50
    # 单次推理允许生成的最大令牌数。
    model_max_output_tokens: int = 2048
    # 整个任务的执行时限，Worker 重试时沿用原截止时间。
    task_max_execution_seconds: int = 300
    # 是否启用模型抽取，默认关闭以便离线运行。
    llm_extraction_enabled: bool = False

    # 显式文件参数只对 SQLite 生效，避免在 API 和 Worker 间混用后端。
    def storage(
        self, db: Path | None = None, checkpoint: Path | None = None
    ) -> tuple[Database, Database]:
        if self.database_url is not None:
            if db is not None or checkpoint is not None:
                raise ValueError("Remove --db and --checkpoint for a server database")
            return self.database_url, self.database_url
        return db or self.db_path, checkpoint or self.checkpoint_path

    # 类工厂方法。加载 .env 与环境变量，转换类型并校验范围，启动时即可发现错误配置。
    @classmethod
    def from_env(cls, *, read_storage: bool = True) -> "RuntimeSettings":
        # 本机私有连接配置优先于受版本管理的 .env，进程环境变量优先级最高。
        # 不回写 os.environ，避免重复读取时沿用之前的数据库配置。密码中的 ${...} 保持原文。
        sources = (
            dict(os.environ),
            dotenv_values(".env.local", interpolate=False),
            dotenv_values(".env", interpolate=False),
        )
        values = {
            key: value
            for source in reversed(sources)
            for key, value in source.items()
            if value is not None
        }
        get = values.get
        raw_mode = get("IS_MOCK", "true").strip().lower()
        if raw_mode not in ("true", "false"):
            raise ValueError("IS_MOCK must be true or false")
        production = raw_mode == "false"
        port = int(get("LEAD_AGENT_PORT", "8000"))
        poll_seconds = float(get("LEAD_AGENT_WORKER_POLL_SECONDS", "2.0"))
        provider = get("LEAD_AGENT_MODEL_PROVIDER", "deepseek").lower()
        if provider not in {"deepseek", "chatgpt", "qwen"}:
            raise ValueError(
                "LEAD_AGENT_MODEL_PROVIDER must be deepseek, chatgpt or qwen"
            )
        timeout = float(get("LEAD_AGENT_MODEL_TIMEOUT_SECONDS", "60"))
        max_calls = int(get("LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK", "50"))
        max_output_tokens = int(get("LEAD_AGENT_MODEL_MAX_OUTPUT_TOKENS", "2048"))
        task_max_execution_seconds = int(
            get("LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS", "300")
        )
        if not 1 <= port <= 65535:
            raise ValueError("LEAD_AGENT_PORT must be between 1 and 65535")
        if poll_seconds < 0.1:
            raise ValueError("LEAD_AGENT_WORKER_POLL_SECONDS must be at least 0.1")
        if timeout <= 0:
            raise ValueError("LEAD_AGENT_MODEL_TIMEOUT_SECONDS must be positive")
        if not 1 <= max_calls <= 50:
            raise ValueError(
                "LEAD_AGENT_MODEL_MAX_CALLS_PER_TASK must be between 1 and 50"
            )
        if not 1 <= max_output_tokens <= 8192:
            raise ValueError(
                "LEAD_AGENT_MODEL_MAX_OUTPUT_TOKENS must be between 1 and 8192"
            )
        if not 1 <= task_max_execution_seconds <= 86400:
            raise ValueError(
                "LEAD_AGENT_TASK_MAX_EXECUTION_SECONDS must be between 1 and 86400"
            )
        provider_key = {
            "deepseek": "DEEPSEEK_API_KEY",
            "chatgpt": "OPENAI_API_KEY",
            "qwen": "QWEN_API_KEY",
        }[provider]
        return cls(
            is_mock=not production,
            run_tenant=get("LEAD_AGENT_RUN_TENANT", "").strip(),
            run_token=get("LEAD_AGENT_RUN_TOKEN", "").strip() if production else "",
            # 本地工作台只读模型配置，不解析或连接正式业务库。
            database_url=database_from_env(sources) if read_storage else None,
            db_options=database_options(values) if read_storage else DatabaseOptions(),
            db_path=Path(get("LEAD_AGENT_RUN_DB_PATH", "build/production/runs.sqlite"))
            if production
            else Path(get("LEAD_AGENT_DB_PATH", "build/data/lead-agent.sqlite")),
            checkpoint_path=Path(
                get("LEAD_AGENT_CHECKPOINT_PATH", "build/data/checkpoints.sqlite")
            ),
            host=get("LEAD_AGENT_HOST", "127.0.0.1"),
            port=port,
            yunke_inbox="" if production else get("PPVVCC_YUNKE_INBOX", "").strip(),
            workbench_tenant=get("LEAD_AGENT_WORKBENCH_TENANT", "demo-tenant").strip(),
            worker_poll_seconds=poll_seconds,
            model_provider=provider,  # type: ignore[arg-type]
            model_name=get("LEAD_AGENT_MODEL") or None,
            model_base_url=get("LEAD_AGENT_MODEL_BASE_URL") or None,
            model_api_key=get(provider_key) or None,
            model_timeout_seconds=timeout,
            model_max_calls_per_task=max_calls,
            model_max_output_tokens=max_output_tokens,
            task_max_execution_seconds=task_max_execution_seconds,
            llm_extraction_enabled=get(
                "LEAD_AGENT_LLM_EXTRACTION_ENABLED", "false"
            ).lower()
            in {"1", "true", "yes", "on"},
        )


# 部署时显式限制连接数。拒绝非法布尔值，避免意外开启 DDL。
def database_options(values) -> DatabaseOptions:
    enabled = values.get("DB_AUTO_INIT", "true").strip().lower()
    if enabled not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
        raise ValueError("DB_AUTO_INIT must be true or false")
    return DatabaseOptions(
        auto_init=enabled in {"true", "1", "yes", "on"},
        pool_size=int(values.get("DB_POOL_SIZE", "10")),
        max_overflow=int(values.get("DB_MAX_OVERFLOW", "20")),
    )


# 按配置来源选择连接方式，避免旧文件中的 URL 覆盖进程显式指定的分项配置。
def database_from_env(sources=None) -> URL | None:
    sources = sources or (os.environ,)
    aliases = {"pgsql": "postgresql", "postgres": "postgresql"}
    drivers = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql"}
    values = {
        k: v for source in reversed(sources) for k, v in source.items() if v is not None
    }
    mode = next(
        (
            src
            for src in sources
            if any(
                k in src
                for k in ("DB_TYPE", "LEAD_AGENT_DB_TYPE", "LEAD_AGENT_DATABASE_URL")
            )
        ),
        {},
    )
    kind = (mode.get("DB_TYPE") or mode.get("LEAD_AGENT_DB_TYPE") or "").strip().lower()
    kind = aliases.get(kind, kind)
    raw = (mode.get("LEAD_AGENT_DATABASE_URL") or "").strip()
    if raw:
        try:
            url = make_url(raw)
        except (ValueError, TypeError, ArgumentError):
            raise ValueError("Invalid LEAD_AGENT_DATABASE_URL") from None
        backend = aliases.get(url.get_backend_name(), url.get_backend_name())
        if backend not in drivers or (kind and kind != backend):
            raise ValueError(
                "Database type and LEAD_AGENT_DATABASE_URL must match mysql or pgsql"
            )
        if not url.host or not url.username or not url.database:
            raise ValueError("Database URL requires user, host and database")
        return url.set(drivername=drivers[backend])
    if kind in ("", "sqlite"):
        return None
    # 旧版仅指定类型却漏填 URL 时，避免误连默认配置中的示例主机。
    if "DB_TYPE" not in mode and "DB_HOST" not in mode:
        raise ValueError("Specify LEAD_AGENT_DATABASE_URL or use DB_TYPE with DB_HOST")
    if kind not in drivers:
        raise ValueError("DB_TYPE must be sqlite, mysql or pgsql")
    for key in ("DB_HOST", "DB_NAME", "DB_USERNAME"):
        if not values.get(key, "").strip():
            raise ValueError(f"{key} is required for {kind}")
    port = int(values.get("DB_PORT") or (3306 if kind == "mysql" else 5432))
    if not 1 <= port <= 65535:
        raise ValueError("DB_PORT must be between 1 and 65535")
    # URL.create 接收原始密码，@、#、:、/ 等字符无需手动转义。
    return URL.create(
        drivers[kind],
        username=values["DB_USERNAME"].strip(),
        password=values.get("DB_PASSWORD"),
        host=values["DB_HOST"].strip(),
        port=port,
        database=values["DB_NAME"].strip(),
    )
