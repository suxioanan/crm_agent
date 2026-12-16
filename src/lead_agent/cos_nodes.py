"""消费授权的云客证据页，生成可复核的 COS 草案。整个模块不直接写 COS 或 ATL。"""

import json
import re
from datetime import datetime, timezone


def obj(value):
    return json.loads(value) if isinstance(value, str) else value


# 仅接受与原始载体一致的附件，避免把 OCR、通话备注当作客户语音。
MEDIA = {
    "voice": {"wechat_voice", "asr"},
    "audio": {"wechat_voice", "asr"},
    "wechat_voice": {"wechat_voice", "asr"},
    "phone": {"phone_recording", "asr"},
    "wechat_call": {"wechat_call", "asr"},
    "image": {"ocr", "image"},
    "video": {"video", "asr", "ocr"},
}
NEGATIVE = re.compile(
    r"不需要|不买|暂缓|取消|不采购|没有需求|无需|不考虑|暂停|(?:暂无|没有|无|不再|不用|不打算|不计划|不准备|放弃|停止|暂不).{0,10}(?:采购|购买|下单|报价|试点|改造|询价|需求)|采购.{0,6}(?:搁置|终止|作废)"
)
UNCERTAIN = re.compile(
    r"还没|尚未|未定|待定|不确定|待确认|未确认|没确定|再说|待审批|待核实|未通过|未批准|暂时|可能|预计|能否|是否|吗|[？?]"
)


def media_text(kind, attachments):
    clips = []
    for a in attachments:
        if not isinstance(a, dict) or a.get("kind") not in MEDIA[kind]:
            continue
        d = a.get("detail") or {}
        text = (d.get("body") or {}).get("text") or " ".join(
            seg.get("text", "") for seg in d.get("segments", [])
        )
        if isinstance(text, str) and text.strip():
            clips.append(text.strip())
    return " ".join(dict.fromkeys(clips))


def own_text(raw, blocks):
    # 引用、转发或越界片段不可回退成整段原文。
    pieces = []
    end = 0
    for block in blocks:
        if block.get("kind") != "text":
            continue
        a, b = block.get("start"), block.get("end")
        if type(a) is not int or type(b) is not int or not end <= a < b <= len(raw):
            raise ValueError("正文坐标无效")
        pieces.append(raw[a:b])
        end = b
    return " ".join(pieces).strip()


def evidence_identity(rows):
    if not isinstance(rows, list):
        raise ValueError("请提供证据数组")
    scope = rows[0].get("scope") if rows and isinstance(rows[0], dict) else None
    if rows and (
        not isinstance(scope, dict)
        or any(not scope.get(k) for k in ("company", "sales", "account", "peer"))
    ):
        raise ValueError("证据缺少完整客户范围")
    bindings = set()
    for r in rows:
        if (
            not isinstance(r, dict)
            or not r.get("key")
            or not isinstance(r.get("quote"), str)
        ):
            raise ValueError("证据缺少来源编号或原文")
        if scope != r.get("scope"):
            raise ValueError("不能混用不同客户范围的证据")
        scope = r.get("scope")
        if r.get("binding"):
            if not isinstance(r["binding"], str):
                raise ValueError("绑定版本格式无效")
            bindings.add(r["binding"])
    if len(bindings) > 1 or (bindings and any(not r.get("binding") for r in rows)):
        raise ValueError("账号绑定版本不一致，需重新核实")
    return scope, next(iter(bindings), None)


def instant(value):
    """只有带时区的时间才可跨来源比较，统一换算成 UTC。"""
    if isinstance(value, (int, str)) and re.fullmatch(r"\d{10}|\d{13}", str(value)):
        try:
            return datetime.fromtimestamp(
                int(value) / (1000 if len(str(value)) == 13 else 1), timezone.utc
            )
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str):
        return None
    try:
        value = datetime.fromisoformat(value)
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except (ValueError, OverflowError):
        return None


def time_order(row):
    return instant(row.get("at")) or datetime.min.replace(tzinfo=timezone.utc)


def after_baseline(row, task):
    """不能证明晚于基准的材料只做待核查提示。"""
    cutoff = instant(task.get("baseline_at"))
    at = instant(row.get("at"))
    return bool(cutoff and at and at > cutoff)


def project_of(row):
    return str(row.get("project_id") or row.get("opportunity_id") or "").strip()


def project_scope(rows):
    projects = {project_of(r) for r in rows}
    if len(projects) > 1:
        raise ValueError("不同项目或项目归属不完整，请先拆分核实")
    return next(iter(projects), "")


def normalize(c, ctx):
    page = obj(c["page"])
    if not isinstance(page, dict) or not isinstance(page.get("items"), list):
        raise ValueError("请传入包含 items 数组的云客证据页")
    rows = page["items"]
    rejected = []
    accepted = {}
    attachments = page.get("attachments_by_record") or {}
    conflicts = set()
    if not isinstance(page.get("coverage") or {}, dict):
        raise ValueError("覆盖范围格式错误")
    scope = {k: str(c[k]) for k in ("company", "sales", "account", "peer")}
    if any(
        not v.strip() or c[k] is None or isinstance(c[k], (dict, list, bool))
        for k, v in scope.items()
    ):
        raise ValueError("分析范围不能为空")
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
            rejected.append(dict(key=f"row-{index + 1}", reason="消息结构异常"))
            continue
        p = row["payload"]
        key = "/".join(
            str(row.get(k) or "") for k in ("source_id", "dataset", "record_id")
        )
        if not isinstance(row.get("dataset"), str):
            rejected.append(dict(key=key, reason="来源数据集缺失"))
            continue
        kind = {
            "yunke_call_record": "phone",
            "yunke_wechat_voice_call": "wechat_call",
        }.get(row.get("dataset"), p.get("media_kind") or "text")
        text = p.get("text") or ""
        msg = p.get("message") or {}
        if (
            not isinstance(msg, dict)
            or not isinstance(text, str)
            or type(kind) not in (int, str)
            or not isinstance(p.get("text_length") or 0, int)
            or (
                p.get("binding_revision") is not None
                and not isinstance(p["binding_revision"], str)
            )
        ):
            rejected.append(dict(key=key, reason="正文格式不正确"))
            continue
        text = text.strip()
        reason = ""
        if (
            row.get("source_id") != "yunke_warehouse"
            or not row.get("record_id")
            or row.get("dataset")
            not in (
                "yunke_wechat_message",
                "yunke_call_record",
                "yunke_wechat_voice_call",
            )
        ):
            reason = "来源或主键不完整"
        elif (
            str(p.get("sales_id", "")) != str(c["sales"])
            or str(p.get("account_id", "")) != str(c["account"])
            or str(p.get("company_code", "")) != str(c["company"])
            or str(p.get("peer_id", "")) != str(c["peer"])
        ):
            reason = "不在本次公司、销售、账号和客户范围内"
        elif (
            p.get("room_id")
            or p.get("peer_type") in ("group", "room")
            or scope["peer"].endswith("@chatroom")
        ) and (
            p.get("direction") != "customer" or p.get("speaker_verified") is not True
        ):
            reason = "群聊发言人未核实，不能归属客户"
        elif (page.get("coverage") or {}).get("selected_binding_revision") and (
            page.get("coverage") or {}
        )["selected_binding_revision"] != p.get("binding_revision"):
            reason = "账号绑定版本不符"
        elif (
            row.get("truncated")
            or (p.get("text_length") or 0) > len(str(p.get("text") or ""))
            or msg.get("gaps")
        ):
            reason = "节选或来源冲突"
        elif msg.get("kind") in ("forward", "merged_forward", "quote") or kind in (
            "forward",
            "emoji",
            "sticker",
        ):
            reason = "转发或表情，不能作为本人原话"
        elif kind in MEDIA:
            try:
                text = media_text(kind, attachments.get(key, []))
            except (TypeError, AttributeError):
                text = ""
            if not text:
                reason = "缺少匹配的已保存转写或 OCR"
            elif p.get("speaker_verified") is not True:
                reason = "媒体发言人或内容归属未核验"
        elif (
            msg.get("blocks")
            and msg.get("kind") in ("text", "reply")
            and kind in ("text", "wechat_text", 1, "1")
        ):
            try:
                text = own_text(p.get("text") or "", msg["blocks"])
            except (TypeError, ValueError, AttributeError):
                reason = "消息正文片段无效"
        elif kind not in ("text", "wechat_text", "1", 1) or msg.get("kind") not in (
            None,
            "text",
        ):
            reason = "无可核实正文"
        if not reason and (
            not text
            or p.get("direction") not in (None, "customer")
            or (p.get("direction") != "customer" and p.get("is_from_me") is not False)
            or ("is_from_me" in p and p.get("is_from_me") is not False)
            or p.get("direction") == "sales"
        ):
            reason = "无客户原话或方向不明"
        if reason:
            rejected.append({"key": key, "reason": reason})
            continue
        item = dict(
            key=key,
            scope=scope,
            kind=kind,
            quote=text,
            at=p.get("occurred_at"),
            project_id=project_of(p),
            revision=p.get("record_revision"),
            binding=p.get("binding_revision"),
        )
        if key in conflicts or (key in accepted and accepted[key] != item):
            if accepted.pop(key, None) is not None:
                rejected.append(dict(key=key, reason="原记录因版本冲突撤回"))
            conflicts.add(key)
            rejected.append(dict(key=key, reason="同一来源有不同版本，需复核"))
        elif key in accepted:
            rejected.append(dict(key=key, reason="重复记录"))
        else:
            accepted[key] = item
    return dict(
        evidence=sorted(accepted.values(), key=time_order),
        issues=rejected,
        coverage=dict(
            total=len(rows),
            usable=len(accepted),
            excluded=len(rows) - len(accepted),
            partial=bool(page.get("next_cursor")),
            scope=scope,
        ),
    )


def combine(c, ctx):
    """合并同一客户前后两段证据，显式标注本轮材料，避免把旧意向当新增。"""
    current, history = obj(c["current"]), obj(c["history"])
    if not isinstance(current, list) or not isinstance(history, list):
        raise ValueError("请传入两组云客证据数组")
    evidence_identity(history + current)
    project_scope(history + current)
    seen = {}
    scope = None
    for recent, rows in ((False, history), (True, current)):
        for row in rows:
            if not row.get("scope") or (scope and scope != row["scope"]):
                raise ValueError("历史材料与当前公司、账号、销售或客户不一致")
            scope = row["scope"]
            key = row["key"]
            if key in seen:
                previous = seen[key]
                if any(
                    previous.get(k) != row.get(k)
                    for k in ("quote", "revision", "binding")
                ):
                    raise ValueError("同一条证据存在版本差异，请核实后重试")
                continue
            seen[key] = {**row, "new": recent}
    return dict(
        evidence=sorted(seen.values(), key=time_order),
        new_count=sum(r["new"] for r in seen.values()),
    )


def match(c, ctx):
    facts, existing = obj(c["facts"]), obj(c["existing"])
    if not isinstance(existing, list):
        raise ValueError("已有商机需要 JSON 数组")
    evidence_identity(facts)
    project = project_scope(facts)
    if any(
        f.get("signal") in ("否定或暂缓", "语义待核实") or NEGATIVE.search(f["quote"])
        for f in facts
    ):
        return dict(candidates=[], count=0, status="存在否定或暂缓，需人工复核")
    candidates = []
    for item in existing:
        if not item.get("id") or not isinstance(item.get("keywords"), list):
            continue
        if project and str(item.get("project_id") or item["id"]) != project:
            continue
        keys = [
            f["key"]
            for f in facts
            if f.get("scope")
            and f["scope"] == item.get("scope")
            and any(
                isinstance(k, str) and k.strip() and k in f["quote"]
                for k in item["keywords"]
            )
        ]
        if keys:
            candidates.append(
                dict(id=item["id"], title=item.get("title"), evidence=keys)
            )
    return dict(
        candidates=candidates,
        count=len(candidates),
        status="待人工确认归属" if candidates else "未匹配，待核实是否新建",
    )


def opportunity(c, ctx):
    records = obj(c["evidence"])
    if not isinstance(records, list):
        raise ValueError("商机提取需要证据数组")
    try:
        evidence_identity(records)
        project_scope(records)
    except ValueError as exc:
        return dict(facts=[], detected=False, status=f"需复核：{exc}")
    facts = []
    for row in records:
        quote = row["quote"].strip()
        signal = None
        if NEGATIVE.search(quote) or re.search(
            r"不再考虑|无意购买|暂时不买|没有采购|停止推进|搁置|已作废", quote
        ):
            signal = "否定或暂缓"
        elif re.search(
            r"如果|假设|未必|不一定|还在考虑|打个比方|听说|别人|转述|据说|[「“].*(采购|购买|报价)|采购部|采购员|采购流程|采购制度|不是我|不代表|不负责|不是.{0,6}采购|采购负责人是|是否采购|采购.*(吗|么|尚未确定|还没定)",
            quote,
        ):
            signal = "语义待核实"
        elif re.search(
            r"采购|购买|下单|报价|想买|试点|改造|要订|询价|需要.{0,10}(设备|台|套|产品|方案|服务|配件)",
            quote,
        ):
            signal = "需求"
        elif re.search(r"预算|审批|验收|交付|[0-9]+[万台套元]", quote):
            signal = "补充"
        if signal:
            facts.append({**row, "signal": signal})
    matched = any(r["signal"] == "需求" for r in facts) and any(
        r.get("new", True) is True for r in facts
    )
    conflict = any(r["signal"] in ("否定或暂缓", "语义待核实") for r in facts)
    return dict(
        facts=facts,
        detected=matched and not conflict,
        status="需复核" if conflict else "候选商机" if matched else "缺少明确需求",
    )


RULES = {
    "P1": ("痛点", "过热|损失|故障|难以|痛点|效率低", "确认客户当前困难及影响"),
    "P2": ("权力", "审批|决策|拍板|负责人|总经理", "请实际决策人确认预算权限"),
    "V1": ("构想", "试点|改造|方案|试用", "确认试点范围和方案"),
    "V2": ("价值", "收益|节省|降低|回报", "确认量化收益及计算口径"),
    "C1": ("控制", "验收|交付|截止|时间表", "确认验收日期和标准"),
    "C2": ("协作", "引荐|安排|对接|配合", "落实双方责任人与下次会议"),
}


def dimensions(c, ctx):
    rows = obj(c["evidence"])
    scope, binding = evidence_identity(rows)
    project = project_scope(rows)
    times = [instant(r.get("at")) for r in rows]
    baseline_at = max(times).isoformat() if times and all(times) else None
    dims = {}
    for code, (title, regex, _) in RULES.items():
        hits = [r for r in rows if re.search(regex, r["quote"])]
        dims[code] = dict(
            title=title,
            project_id=project,
            scope=scope,
            binding=binding,
            baseline=[r["key"] for r in rows],
            baseline_at=baseline_at,
            evidence=[r["key"] for r in hits],
            quotes=[r["quote"] for r in hits],
            state="待人工核实" if hits else "缺证",
        )
    return {"dimensions": dims}


def gaps(c, ctx):
    dims = obj(c["dimensions"])
    result = []
    for k, (_, _, action) in RULES.items():
        d = dims[k]
        if not d["evidence"] or any(
            UNCERTAIN.search(q) or NEGATIVE.search(q) for q in d["quotes"]
        ):
            result.append(
                dict(
                    dimension=k,
                    project_id=d.get("project_id", ""),
                    scope=d.get("scope"),
                    binding=d.get("binding"),
                    baseline=d.get("baseline", d["evidence"]),
                    baseline_at=d.get("baseline_at"),
                    reason="缺证" if not d["evidence"] else "存在未确认事项",
                    target=action,
                    criteria="取得可追溯的客户明确答复，并人工核实",
                    evidence=d["evidence"],
                )
            )
    return dict(gaps=result, count=len(result))


def plan(c, ctx):
    # 在线工作流同时记录计划生成时间；离线直接分析沿用材料基准时间。
    created = datetime.now(timezone.utc) if ctx.get("job") else None

    def cutoff(g):
        at = instant(g.get("baseline_at"))
        if at and created:
            at = max(at, created)
        return at.isoformat() if at else None

    tasks = [
        dict(
            owner=c["owner"],
            project_id=g.get("project_id", ""),
            scope=g.get("scope"),
            binding=g.get("binding"),
            baseline=g.get("baseline", g["evidence"]),
            baseline_at=cutoff(g),
            action=g["target"],
            acceptance=g["criteria"],
            dimension=g["dimension"],
            source=g["evidence"],
            status="待确认",
        )
        for g in obj(c["gaps"])
    ]
    return dict(tasks=tasks, count=len(tasks))


def review(c, ctx):
    rows = obj(c["evidence"])
    result = []
    for t in obj(c["tasks"]):
        pattern = RULES[t["dimension"]][1]
        eligible = [
            r
            for r in rows
            if isinstance(r, dict)
            and r.get("key")
            and isinstance(r.get("quote"), str)
            and t.get("scope")
            and r.get("scope") == t["scope"]
            and t.get("binding") == r.get("binding")
            and project_of(r) == project_of(t)
            and r.get("new", True) is True
            and r["key"] not in t.get("baseline", t.get("source", []))
            and re.search(pattern, r["quote"])
        ]
        needs_time = [
            r["key"]
            for r in eligible
            if not instant(t.get("baseline_at")) or not instant(r.get("at"))
        ]
        candidates = [
            r["key"]
            for r in eligible
            if after_baseline(r, t)
            and not UNCERTAIN.search(r["quote"])
            and not NEGATIVE.search(r["quote"])
            and re.search(pattern, r["quote"])
            and not re.search(
                "尚未|没|暂缓|取消|不同意|不予|不能|不可|不确认", r["quote"]
            )
        ]
        result.append(
            dict(
                task=t,
                new_evidence=list(dict.fromkeys(candidates)),
                time_unverified=needs_time,
                status="待人工验收"
                if candidates
                else "时间待核实"
                if needs_time
                else "需要补证",
            )
        )
    return dict(reviews=result)


def install_cos(register):
    register(
        "HISTORY",
        "合并历史证据",
        ["evidence", "new_count"],
        {"history": ["历史证据数组", "[]"], "current": ["本次证据数组", ""]},
    )(combine)
    register(
        "MATCH",
        "商机归属候选",
        ["candidates", "count", "status"],
        {
            "facts": ["商机事实", ""],
            "existing": ["已有商机（含 id、scope、keywords）", "[]"],
        },
    )(match)
    register(
        "YUNKE",
        "云客证据整理",
        ["evidence", "coverage", "issues"],
        {
            "page": ["证据页 JSON", ""],
            "company": ["公司编码", ""],
            "sales": ["业务人员 ID", ""],
            "account": ["账号 ID", ""],
            "peer": ["客户 ID", ""],
        },
    )(normalize)
    register(
        "OPPORTUNITY",
        "商机线索提取",
        ["detected", "status", "facts"],
        {"evidence": ["客户证据", ""]},
    )(opportunity)
    register(
        "PPVVCC", "PPVVCC 六维核查", ["dimensions"], {"evidence": ["客户证据", ""]}
    )(dimensions)
    register(
        "GAP", "GAP 候选", ["gaps", "count"], {"dimensions": ["六维核查结果", ""]}
    )(gaps)
    register(
        "PLAN",
        "行动计划",
        ["tasks", "count"],
        {"gaps": ["GAP 数组", ""], "owner": ["负责人", ""]},
    )(plan)
    register(
        "RECHECK",
        "任务复检",
        ["reviews"],
        {"tasks": ["任务草稿", ""], "evidence": ["新证据数组", ""]},
    )(review)
