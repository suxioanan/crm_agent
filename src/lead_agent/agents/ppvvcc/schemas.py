"""COS V2 作战室推理 DTO、量表与证据校验。与业务库的权限校验分离。"""

import json
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from lead_agent import review_dates
from lead_agent.agents.ppvvcc.prompts import REVIEW
from lead_agent.agents.ppvvcc.scale import SCALES as SCALES

Code = Literal["P1", "P2", "V1", "V2", "C1", "C2"]
Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)
]
Id = Annotated[
    str,
    Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
]
Score = Annotated[int, Field(strict=True, ge=0, le=5)]


def uid():
    return str(uuid4())


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Opportunity(DTO):
    name: Text = Field(title="商机名称")
    customer_name: Text = Field(title="客户名称")
    customer_id: Id | None = Field(None, title="客户 UUID（跨商机复用需填写）")
    project_type: Literal["long", "short", "quick"] = Field(
        title="项目周期",
        json_schema_extra={
            "x-enum-labels": {"long": "长周期", "short": "短周期", "quick": "快速成交"}
        },
    )
    stage_key: Text = Field(
        title="当前阶段",
        description="使用 COS 阶段编码，例如 recommend_solution 或 drive_decision",
    )
    product: str | None = Field(
        None, title="产品标识（可选）", min_length=1, max_length=120
    )
    stage_version: int = Field(default=1, ge=1, title="阶段版本")
    id: Id | None = Field(None, title="商机 UUID", description="本地调试留空时自动生成")


class Contact(DTO):
    name: Text = Field(title="主攻联系人姓名", description="主攻联系人不等同于决策人")
    id: Id | None = Field(None, title="联系人 UUID")
    verified: bool = Field(True, title="已核实为本商机主攻联系人")


class Fact(DTO):
    quote: str = Field(min_length=1, max_length=6000, title="沟通原文")
    speaker: str = Field(default="", max_length=120, title="发言人")
    source: Literal["wechat", "wecom", "phone", "meeting", "manual"] = Field(
        title="来源",
        json_schema_extra={
            "x-enum-labels": {
                "wechat": "微信",
                "wecom": "企业微信",
                "phone": "电话",
                "meeting": "会议",
                "manual": "手动录入",
            }
        },
    )
    occurred_at: str = Field(
        title="发生时间",
        json_schema_extra={"format": "date-time"},
    )
    statement_kind: Literal[
        "statement", "confirmation", "commitment", "objection", "other"
    ] = Field(
        "statement",
        title="陈述类型",
        json_schema_extra={
            "x-enum-labels": {
                "statement": "陈述",
                "confirmation": "确认",
                "commitment": "承诺",
                "objection": "异议",
                "other": "其他",
            }
        },
    )
    locator: str = Field("", max_length=300, title="来源定位")
    title: str = Field("", max_length=140, title="沟通标题")
    version: int = Field(1, ge=1, title="活动版本")
    id: Id | None = Field(None, title="证据 UUID")
    revision: int | None = Field(None, ge=1, title="事实修订号")
    opportunity_id: Id | None = Field(None, title="所属商机 UUID")
    summary: str | None = None
    customer_name: str | None = Field(None, title="活动所属客户")
    project_name: str | None = Field(None, title="活动所属项目")
    product: str | None = Field(None, title="活动产品标识")
    identity_key: str | None = Field(
        None, min_length=1, max_length=150, title="发言人映射键（账号范围内）"
    )
    medium: Literal["text", "reply", "voice", "call", "image", "note"] = Field(
        "text",
        title="证据形式",
        json_schema_extra={
            "x-enum-labels": {
                "text": "文本",
                "reply": "引用回复",
                "voice": "语音",
                "call": "通话",
                "image": "图片",
                "note": "笔记",
            }
        },
    )
    author_contact_id: Id | None = Field(None, title="已核实的发言人 UUID")
    written: bool | None = Field(None, title="原件为书面记录（含已核实邮件）")
    active: bool = Field(True, json_schema_extra={"x-widget": "hidden"})
    can_correct: bool = Field(False, json_schema_extra={"x-widget": "hidden"})
    role: Literal["unknown", "sales", "supporter", "power_supporter"] = Field(
        "unknown",
        title="已核实的发言人角色",
        json_schema_extra={
            "x-enum-labels": {
                "unknown": "未核实",
                "sales": "销售",
                "supporter": "支持者",
                "power_supporter": "权力支持者",
            }
        },
    )

    @model_validator(mode="after")
    def valid(self):
        at = datetime.fromisoformat(self.occurred_at)
        if at.tzinfo is None or at > datetime.now(timezone.utc) or not self.active:
            raise ValueError("仅使用有效、带时区且不在未来的活动记录")
        return self


def check_scope(e, op):
    """对外部明确标注的归属做严格匹配，不从联系人姓名推断客户。"""
    for field, key in [
        ("customer_name", "customer_name"),
        ("project_name", "name"),
        ("product", "product"),
    ]:
        val = getattr(e, field)
        if val and op.get(key) and val.casefold() != op[key].casefold():
            raise ValueError(f"活动 {field} 与当前商机不一致，请核实后重选")


class Control(DTO):
    score: Score = Field(title="COS 已保存的 C1 分数")
    reason: Text = Field(title="原有控制判断与评审依据")
    evidence_ids: list[Id] = Field(min_length=1, title="已选证据 UUID")


class Binding(DTO):
    """单商机中的发言人绑定。候选不能证明本人身份，身份本身也不能证明角色。"""

    identity_key: str = Field(min_length=1, max_length=150, title="发言人映射键")
    contact_id: Id = Field(title="联系人 UUID")
    method: Literal["candidate", "exact", "confirmed"] = Field(
        title="核实方式", description="候选、唯一账号匹配、人工核实"
    )
    valid_from: AwareDatetime = Field(title="生效时间")
    valid_to: AwareDatetime | None = Field(None, title="失效时间")
    role: Literal["unknown", "supporter", "power_supporter"] = Field(
        "unknown", title="已核实的商机角色"
    )
    role_basis: str = Field("", max_length=300, title="角色认定依据")

    @model_validator(mode="after")
    def check(self):
        if self.valid_to and self.valid_to <= self.valid_from:
            raise ValueError("绑定失效时间必须晚于生效时间")
        if self.role != "unknown" and (
            not self.role_basis or self.method != "confirmed"
        ):
            raise ValueError("角色需要人工核实及可追溯的依据")
        return self


class ContactCandidate(DTO):
    """业务系统明确绑定本商机的联系人。候选不能直接授予项目角色。"""

    id: Id = Field(title="联系人 UUID")
    opportunity_id: Id = Field(title="所属商机 UUID")
    name: Text = Field(title="联系人")
    source: Literal["primary", "participant", "plan", "activity"] = Field(
        title="来源（已确认主攻、参与人、计划、活动）"
    )
    registered_at: AwareDatetime = Field(title="登记时间")


class Case(DTO):
    contact_candidates: list[ContactCandidate] = Field(
        default_factory=list, max_length=50, title="本商机主攻联系人候选"
    )
    evidence_mode: Literal["snapshot", "incremental"] = Field(
        "snapshot",
        title="本轮证据范围",
        description="snapshot 以提交的完整清单为准，incremental 合并上次已确认的本单证据。",
    )

    load_archive: bool = Field(
        False,
        title="读取本商机历史档案",
        description="仅读取 API 已配置的租户档案，需提供商机 UUID 和截止时间",
    )
    bindings: list[Binding] = Field(
        default_factory=list, max_length=100, title="联系人身份映射"
    )
    opportunity: Opportunity = Field(title="商机快照")
    primary_contact: Contact = Field(title="当前主攻联系人")
    evidence: list[Fact] = Field(min_length=1, max_length=50, title="本单已选活动")
    history: list[Fact] = Field(
        default_factory=list, max_length=50, title="历史沟通（与本轮合计最多 50 条）"
    )
    as_of: datetime | None = Field(None, title="分析截止时间（含时区）")
    control: Control | None = Field(
        None, title="已有 C1 控制判断", description="没有已核实分值时留空"
    )

    @model_validator(mode="after")
    def scoped(self):
        if any(
            c.opportunity_id != self.opportunity.id
            or not int(c.id.replace("-", ""), 16)
            for c in self.contact_candidates
        ):
            raise ValueError("候选人必须提供有效联系人编号并属于本商机")
        if len({c.id for c in self.contact_candidates}) != len(self.contact_candidates):
            raise ValueError("同一候选人仅保留最新有效关系")
        if (
            self.opportunity.id == "00000000-0000-0000-0000-000000000000"
            or self.opportunity.customer_id == "00000000-0000-0000-0000-000000000000"
        ):
            raise ValueError("商机和客户不能使用全零 UUID")
        if self.load_archive and (not self.as_of or not self.opportunity.id):
            raise ValueError("补全历史需要商机 UUID 和分析截止时间")
        rows = self.evidence + self.history
        if len(rows) > 50:
            raise ValueError("历史与本轮活动合计不能超过 50 条")
        if self.as_of and (
            self.as_of.tzinfo is None
            or any(datetime.fromisoformat(e.occurred_at) > self.as_of for e in rows)
        ):
            raise ValueError("截止时间须含时区且不能使用截止时间之后的证据")
        for e in rows:
            check_scope(e, self.opportunity.model_dump())
        ids = [e.id for e in rows if e.id]
        if len(ids) != len(set(ids)) or any(
            e.opportunity_id and e.opportunity_id != self.opportunity.id for e in rows
        ):
            raise ValueError("活动重复或不属于当前商机")
        if self.control and (
            not set(self.control.evidence_ids) <= set(ids)
            or len(set(self.control.evidence_ids)) != len(self.control.evidence_ids)
        ):
            raise ValueError("C1 只能引用本轮已选的活动，且不能重复")
        return self


class Dimension(DTO):
    key: Code
    score: Score | None
    reason: Text
    evidence_ids: list[str] = Field(default_factory=list)


class Plan(DTO):
    title: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=2000)
    criteria: str = Field(min_length=1, max_length=2000)
    fallback: str = Field(default="", max_length=2000)


class Gap(DTO):
    dimension: Code
    title: str = Field(min_length=1, max_length=140)
    reason: Text
    target: Text
    criteria: Text
    evidence_ids: list[str] = Field(default_factory=list)
    plan: Plan | None = None


class Analysis(DTO):
    dimensions: list[Dimension] = Field(min_length=6, max_length=6)
    gaps: list[Gap] = Field(default_factory=list, max_length=20)


class Review(DTO):
    dates: list[review_dates.DateClaim] = Field(default_factory=list, max_length=100)
    outcome: Literal["ready_for_confirmation", "needs_evidence", "conflict", "deferred"]
    summary: Text
    matched_evidence_ids: list[str] = Field(default_factory=list)
    missing: list[Text] = Field(default_factory=list, max_length=20)


def facts(rows, op):
    result = []
    for raw in rows:
        item = Fact.model_validate(raw).model_dump(exclude_none=True)
        if item.pop("opportunity_id", op) != op:
            raise ValueError("不能引用其他商机的活动")
        item.setdefault("id", uid())
        item.setdefault("revision", item["version"])
        result.append(item)
    if len(set(x["id"] for x in result)) != len(result):
        raise ValueError("活动编号不能重复")
    return sorted(
        result, key=lambda r: datetime.fromisoformat(r["occurred_at"]), reverse=True
    )


def snapshot(s):
    """仅使用本单选中且有效的沟通活动，冻结阶段、主攻联系人与每条活动版本。"""
    case = Case.model_validate({k: s[k] for k in Case.model_fields if k in s})
    op = case.opportunity.model_dump(exclude_none=True)
    contact = case.primary_contact.model_dump(exclude_none=True)
    op.setdefault("id", uid())
    contact.setdefault("id", uid())
    rows = facts(s["evidence"] + (s.get("history") or []), op["id"])
    return dict(
        context=dict(opportunity=op, primary_contact=contact, evidence=rows),
        versions={e["id"]: e["version"] for e in rows},
        analysis_id=uid(),
    )


def alias_payload(payload):
    """仅模型请求使用短编号，返回 COS 对象前严格映射回 UUID。"""
    mapping = {f"E{i}": x["id"] for i, x in enumerate(payload["evidence"], 1)}
    rows = [
        {**row, "id": key}
        for key, row in zip(mapping, payload["evidence"], strict=True)
    ]
    return {**payload, "evidence": rows}, mapping


def references(ids, mapping, required=False, label="复检"):
    if (
        (required and not ids)
        or len(set(ids)) != len(ids)
        or not set(ids) <= mapping.keys()
    ):
        raise ValueError(f"{label} 证据引用未选中、重复或缺失，请检查模型原文")
    return [mapping[k] for k in ids]


def structured_call(model, operation, payload, prompt, schema):
    """抽取、行动建议与两类复检共用同一 LangChain 客户端和序列化规则。"""
    if not model:
        raise ValueError("作战室推理需要启用模型")
    if hasattr(type(model), "for_workroom"):
        model = model.for_workroom()
    return model.generate_structured(
        system_prompt=prompt,
        user_prompt=json.dumps(
            dict(operation=operation, input=payload), ensure_ascii=False, sort_keys=True
        ),
        response_model=schema,
    )


def infer(model, operation, payload):
    if model is None:
        raise ValueError(
            "COS 推理需要已配置的模型，请在 API 和 Worker 启用模型后新建分析"
        )
    short, mapping = alias_payload(payload)
    allowed = "本轮允许的证据编号仅有 " + ", ".join(mapping) + "。"
    answer = structured_call(model, operation, short, REVIEW + "\n" + allowed, Review)
    return answer.model_dump(), mapping


def validate(s):
    """还原活动 UUID，校验六维、整数分与引用，只有六维完整时才计算总分。"""
    result = Analysis.model_validate(s["raw"])
    mapping = s["refs"]
    if {d.key for d in result.dimensions} != set(SCALES):
        raise ValueError("必须且只能包含六个不同维度")
    dims = {}
    for d in result.dimensions:
        row = d.model_dump()
        row["evidence_ids"] = references(d.evidence_ids, mapping, label=d.key)
        if d.score is not None and not d.evidence_ids:
            row.update(
                score=None,
                reason=f"{d.key} 原建议 {d.score} 分未引用活动，已撤销分数，请补充证据。",
            )
        # 已知角色与档位冲突时保留原始草稿，正式分留空，不自行推算另一档。
        threshold = {"P1": 4, "P2": 3, "V1": 4, "V2": 3, "C2": 2}
        if (
            d.key in threshold
            and row["score"] is not None
            and d.score >= threshold[d.key]
        ):
            cited = [
                e for e in s["context"]["evidence"] if e["id"] in row["evidence_ids"]
            ]
            if all(e["role"] in ("supporter", "sales") for e in cited):
                row.update(
                    score=None,
                    reason="引用中只有销售或普通支持者，无法核实权力支持者行为。请补充或修正角色。",
                )
        if d.key == "C1":
            row["score"] = None
            if s.get("control"):
                row.update(s["control"])
        dims[d.key] = row
    gaps = []
    for g in result.gaps:
        row = g.model_dump(exclude_none=True)
        row["evidence_ids"] = references(
            g.evidence_ids, mapping, label=f"{g.dimension} GAP"
        )
        gaps.append(row)
    scores = [row["score"] for row in dims.values()]
    return dict(
        analysis=dict(dimensions=[dims[k] for k in SCALES], gaps=gaps),
        total=sum(scores) if None not in scores else None,
    )


class Result(DTO):
    result: dict
