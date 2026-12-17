"""API 与 Worker 共用的运行记录。每次节点重试、恢复都分配独立编号。"""

import hashlib
import inspect
import json
import textwrap
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from time import perf_counter
from uuid import uuid4

from langgraph.errors import GraphInterrupt

from lead_agent.agents.lead_discovery.diagram import NOTES
from lead_agent.agents.lead_discovery.schemas import (
    ExtractedCandidateFacts,
    LeadCandidate,
)
from lead_agent.agents.lead_discovery.workflows import EXTRA
from lead_agent.llm import structured_prompt

# 只在当前节点执行上下文收集调用，避免并发任务之间共用一个可变列表。
_calls: ContextVar[list | None] = ContextVar("model_calls", default=None)


def capture_model(
    model,
    system,
    user,
    source,
    elapsed,
    facts=None,
    inputs=None,
    outputs=None,
    exchange=None,
):
    calls = _calls.get()
    if calls is None:
        return
    prompt = (
        exchange["user"]
        if exchange
        else structured_prompt(user, ExtractedCandidateFacts)
    )
    template = system + "\n" + prompt.replace(source, "{source}")
    calls.append(
        dict(
            model=model,
            system=system,
            user=prompt,
            response=exchange["response"] if exchange else None,
            ms=elapsed,
            input_tokens=inputs,
            output_tokens=outputs,
            template=template,
            prompt_hash=hashlib.sha256(template.encode()).hexdigest(),
            output=facts.model_dump(mode="json") if facts is not None else None,
        )
    )


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


# 事件表保留输入、输出快照。模型请求只保存一份，回放时按节点执行 ID 组装。
def append_event(db, task_id, kind, node_run_id=None, **fields):
    db.execute(
        """INSERT INTO agent_run_event(task_id,node_run_id,created,payload)
                  VALUES (?,?,?,?)""",
        (task_id, node_run_id, now(), encode({"kind": kind, **fields})),
    )


class RunObserver:
    def __init__(self, repo, provider, workflow=None):
        self.workflow = workflow
        self.repo = repo
        self.provider = provider
        self.nodes = []

    def observe(self, node):
        name = node.__name__
        lines, number = inspect.getsourcelines(node)
        if hasattr(node, "workflow_spec"):
            title, tool, inputs, logic, outputs = EXTRA[node.workflow_spec.kind]
        else:
            title, tool, inputs, logic, outputs, _ = NOTES[name]
        self.nodes.append(
            dict(
                id=name,
                inputs=inputs,
                outputs=outputs,
                title=title,
                tool=tool,
                logic=logic,
                line=number,
                code=textwrap.dedent("".join(lines)),
            )
        )

        @wraps(node)
        def wrapped(state):
            task_id = state["task_id"]
            run_id = str(uuid4())
            with self.repo.connect() as db:
                db.execute(
                    """INSERT INTO agent_node_run(node_run_id,task_id,node_name,status,started_at)
                              VALUES (?,?,?,'start',?)""",
                    (run_id, task_id, name, now()),
                )
                append_event(db, task_id, "start", run_id, node=name, input=state)
            calls = []
            token = _calls.set(calls)
            start = perf_counter()
            try:
                result = node(state)
            except GraphInterrupt as exc:
                self.finish(
                    task_id,
                    run_id,
                    name,
                    "pause",
                    start,
                    calls,
                    output=exc.args[0][0].value,
                )
                raise
            except Exception as exc:
                self.finish(
                    task_id,
                    run_id,
                    name,
                    "error",
                    start,
                    calls,
                    error=type(exc).__name__,
                )
                raise
            finally:
                _calls.reset(token)
            self.finish(task_id, run_id, name, "finish", start, calls, output=result)
            return result

        return wrapped

    def finish(self, task_id, run_id, name, kind, start, calls, **fields):
        elapsed = round((perf_counter() - start) * 1000, 2)
        if name == "extract" and not self.provider and kind == "finish":
            from lead_agent.agents.lead_discovery.graph import extraction_prompts

            previews = []
            for candidate in fields["output"].get("candidates", []):
                system, user = extraction_prompts(
                    LeadCandidate.model_validate(candidate), self.workflow
                )
                previews.append(
                    dict(
                        preview=True,
                        system=system,
                        user=structured_prompt(user, ExtractedCandidateFacts),
                    )
                )
            fields["calls"] = previews
        with self.repo.connect() as db:
            db.execute(
                "UPDATE agent_node_run SET status=?,duration_ms=? WHERE node_run_id=?",
                (kind, elapsed, run_id),
            )
            for call in calls:
                template = call.pop("template")
                db.insert_once(
                    "INSERT INTO agent_prompt_version(prompt_hash,template) VALUES (?,?)",
                    (call["prompt_hash"], template),
                    "prompt_hash",
                )
                db.execute(
                    """INSERT INTO agent_model_call(node_run_id,prompt_hash,model_name,
                              input_tokens,output_tokens,duration_ms,detail) VALUES (?,?,?,?,?,?,?)""",
                    (
                        run_id,
                        call["prompt_hash"],
                        call["model"],
                        call["input_tokens"],
                        call["output_tokens"],
                        call["ms"],
                        encode(call),
                    ),
                )
            append_event(db, task_id, kind, run_id, node=name, ms=elapsed, **fields)


# 调用方先校验任务所属租户，事件查询仍按任务与可见租户双重限定。
def events(repo, task_id, tenant, after=0):
    with repo.connect() as db:
        rows = db.execute(
            """SELECT e.* FROM agent_run_event e JOIN agent_run r USING(task_id)
                         WHERE e.task_id=? AND r.tenant_id=? AND e.id>? ORDER BY e.id""",
            (task_id, tenant, after),
        ).fetchall()
        result = []
        for row in rows:
            data = json.loads(row["payload"])
            if (
                data.get("node") == "extract"
                and data["kind"] in ("finish", "error")
                and "calls" not in data
            ):
                data["calls"] = [
                    json.loads(call["detail"])
                    for call in db.execute(
                        "SELECT detail FROM agent_model_call WHERE node_run_id=? ORDER BY id",
                        (row["node_run_id"],),
                    )
                ]
            result.append(dict(id=row["id"], time=row["created"], **data))
        return result
