"""按租户保存只增不改的资源版本。端点和密钥只在服务端解析。"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from time import perf_counter
from typing import Literal
from uuid import uuid4

from dotenv import dotenv_values
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from lead_agent.llm import ModelProviderError, OpenAICompatibleProvider


def now():
    return datetime.now(timezone.utc).isoformat()


def connections():
    env = {**dotenv_values(".env.local", interpolate=False), **os.environ}
    try:
        aliases = json.loads(env.get("STUDIO_MODEL_CONNECTIONS") or "{}")
    except ValueError:
        aliases = None
    if not isinstance(aliases, dict):
        logging.getLogger(__name__).warning(
            "STUDIO_MODEL_CONNECTIONS 格式错误，跳过自定义连接"
        )
        return {}
    return {
        name: dict(base_url=v["url"], api_key=env.get(v["key"]), model_name=v["model"])
        for name, v in aliases.items()
        if name != "default"
        and isinstance(v, dict)
        and all(
            isinstance(v.get(k), str) and v[k].strip() for k in ("url", "key", "model")
        )
        and env.get(v["key"])
    }


class Asset(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["model", "prompt", "knowledge", "suite"]
    title: str = Field(min_length=1, max_length=100)
    body: dict[str, str]
    version: int = Field(default=0, ge=0)


def check(a):
    b = a.body
    required = {
        "model": {"connection", "input_price", "output_price"},
        "prompt": {"system", "user"},
        "knowledge": {"text"},
        "suite": {"cases"},
    }[a.kind]
    if (
        set(b) != required
        or any(not v.strip() for v in b.values())
        or len(a.model_dump_json().encode()) > 125000
    ):
        raise ValueError("字段不完整或资源超过 125 KB")
    if a.kind == "model":
        if b["connection"] not in ["default", *connections()]:
            raise ValueError("模型连接不存在")
        for k in ["input_price", "output_price"]:
            if b[k] != "unknown" and not 0 <= float(b[k]) <= 1000000:
                raise ValueError("请输入每百万 Token 的人民币单价，未知时填 unknown")
    if a.kind == "prompt" and "{{input}}" not in b["user"]:
        raise ValueError("用户提示词须包含 {{input}}")
    if a.kind == "suite":
        cases = json.loads(b["cases"])
        if not isinstance(cases, list) or not 1 <= len(cases) <= 30:
            raise ValueError("评测集须包含 1 到 30 个样本")
        for c in cases:
            if (
                not isinstance(c, dict)
                or not isinstance(c.get("inputs"), dict)
                or not isinstance(c.get("expected"), str)
                or not c["expected"].strip()
                or c.get("match", "contains") not in ("contains", "exact")
                or any(
                    not isinstance(v, str) or not v.strip()
                    for v in c["inputs"].values()
                )
            ):
                raise ValueError(
                    "样本须包含 inputs 对象及非空 expected，match 支持 contains 或 exact"
                )


def asset_row(r):
    d = dict(r)
    if "body" in d:
        d["body"] = json.loads(d["body"])
    d["ref"] = d["asset_id"] + "@" + str(d["version"])
    return d


def lookup(db, tenant, ref, kind):
    key, sep, v = ref.partition("@")
    if not sep or not re.fullmatch("[1-9][0-9]{0,7}", v):
        raise ValueError("请选择已保存的资源版本")
    r = db.execute(
        "SELECT * FROM studio_asset WHERE tenant_id=? AND asset_id=? AND version=? AND kind=?",
        (tenant, key, int(v), kind),
    ).first()
    if not r:
        raise ValueError("资源版本不存在或类型不匹配")
    return asset_row(r)


def resources(db, tenant, *, metadata_only=False):
    columns = "asset_id,version,title,kind,created" if metadata_only else "*"
    return [
        asset_row(r)
        for r in db.execute(
            f"SELECT {columns} FROM studio_asset WHERE tenant_id=? ORDER BY created DESC",
            (tenant,),
        )
    ]


def provider(alias, default):
    if alias == "default":
        if default is None:
            raise ValueError("服务端未启用默认模型")
        return default
    config = connections().get(alias)
    if not config:
        raise ValueError("模型连接不可用")
    return OpenAICompatibleProvider(provider_name=alias, **config)


def generate(ctx, system, user, schema, profile=None):
    profile = profile or {
        "connection": "default",
        "input_price": "unknown",
        "output_price": "unknown",
    }
    client = provider(profile["connection"], ctx["provider"])
    begin = perf_counter()
    tok_in = tok_out = cost = None
    status = "FAILED"
    try:
        rich = getattr(client, "generate_structured_with_usage", None)
        params = dict(system_prompt=system, user_prompt=user, response_model=schema)
        if callable(rich):
            answer = rich(**params)
            if "exchanges" in ctx and getattr(answer, "exchange", None):
                ctx["exchanges"].append(answer.exchange)
            output = answer.output
            tok_in, tok_out = answer.usage.input_tokens, answer.usage.output_tokens
        else:
            output = client.generate_structured(**params)
        parsed = schema.model_validate(output)
        status = "OK"
        result = {
            "answer": parsed.answer,
            "mode": client.model_name,
            "input_tokens": tok_in,
            "output_tokens": tok_out,
        }
    except ModelProviderError as exc:
        if "exchanges" in ctx and getattr(exc, "exchange", None):
            ctx["exchanges"].append(exc.exchange)
        usage = getattr(exc, "usage", None)
        if usage:
            tok_in, tok_out = usage.input_tokens, usage.output_tokens
        raise
    finally:
        if (
            tok_in is not None
            and tok_out is not None
            and "unknown" not in (profile["input_price"], profile["output_price"])
        ):
            cost = (
                tok_in * float(profile["input_price"])
                + tok_out * float(profile["output_price"])
            ) / 1000000
        with ctx["repo"].connect() as db:
            db.execute(
                """INSERT INTO studio_usage(id,tenant_id,job_id,node,model,input_tokens,output_tokens,cost,duration_ms,status,created)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    uuid4().hex,
                    ctx["tenant"],
                    ctx["job"],
                    ctx.get("path", "") + ctx["node"],
                    client.model_name[:150],
                    tok_in,
                    tok_out,
                    cost,
                    round((perf_counter() - begin) * 1000, 2),
                    status,
                    now(),
                ),
            )

    return {**result, "cost": cost}


def install_assets(app, tenant):
    @app.get("/api/studio-assets")
    def library():
        with app.state.agent.repository.connect() as db:
            rows = resources(db, tenant)
            usage = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM studio_usage WHERE tenant_id=? ORDER BY created DESC LIMIT 100",
                    (tenant,),
                )
            ]
            legacy = [
                dict(r)
                for r in db.execute(
                    """SELECT m.model_name AS model,COUNT(*) AS calls,
            SUM(m.input_tokens) AS tokens_in,SUM(m.output_tokens) AS tokens_out FROM agent_model_call m
            JOIN agent_node_run n ON n.node_run_id=m.node_run_id JOIN agent_run a ON a.task_id=n.task_id
            WHERE a.tenant_id=? GROUP BY m.model_name""",
                    (tenant,),
                )
            ]
            summary = [
                dict(r)
                for r in db.execute(
                    """SELECT model,COUNT(*) AS calls,SUM(input_tokens) AS tokens_in,SUM(output_tokens) AS tokens_out,
              SUM(cost) AS cost,SUM(CASE WHEN cost IS NULL THEN 1 ELSE 0 END) AS unpriced,
              SUM(CASE WHEN status='FAILED' THEN 1 ELSE 0 END) AS failed
              FROM studio_usage WHERE tenant_id=? GROUP BY model""",
                    (tenant,),
                )
            ]
        return dict(
            assets=rows,
            legacy=legacy,
            usage=usage,
            summary=summary,
            connections=["default", *connections()],
            default=getattr(app.state.agent.model_provider, "model_name", None),
        )

    @app.post("/api/studio-assets/{key}")
    def save(key: str, a: Asset):
        try:
            check(a)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        with app.state.agent.repository.connect() as db:
            db.lock_writes()
            if key == "new":
                if a.version:
                    raise HTTPException(409, "新资源版本须为零")
                key = uuid4().hex
            else:
                row = db.execute(
                    "SELECT version,kind FROM studio_asset WHERE tenant_id=? AND asset_id=? ORDER BY version DESC LIMIT 1",
                    (tenant, key),
                ).first()
                if not row or row["kind"] != a.kind or row["version"] != a.version:
                    raise HTTPException(409, "资源版本有变化，请重新打开")
            db.execute(
                """INSERT INTO studio_asset(tenant_id,asset_id,version,kind,title,body,created) VALUES(?,?,?,?,?,?,?)""",
                (
                    tenant,
                    key,
                    a.version + 1,
                    a.kind,
                    a.title,
                    json.dumps(a.body, ensure_ascii=False),
                    now(),
                ),
            )
            return lookup(db, tenant, key + "@" + str(a.version + 1), a.kind)

    @app.post("/api/model-probe/{ref}")
    def probe(ref: str):
        from lead_agent.flow_engine import Answer

        service = app.state.agent
        with service.repository.connect() as db:
            try:
                asset = lookup(db, tenant, ref, "model")
            except ValueError as exc:
                raise HTTPException(404, "模型版本不存在") from exc
        try:
            return generate(
                dict(
                    provider=service.model_provider,
                    repo=service.repository,
                    tenant=tenant,
                    job="probe_" + uuid4().hex,
                    node="probe",
                ),
                "只返回结构化回答",
                "请回复 OK",
                Answer,
                asset["body"],
            )
        except Exception as exc:
            raise HTTPException(
                422, "连接测试失败，请检查服务端连接、额度和模型配置"
            ) from exc
