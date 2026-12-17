"""P2 用原文行为提出角色假设。只有显式人工复核才能修改本轮已核实身份。"""

from collections import Counter

from lead_agent.agents.ppvvcc.rules import grade, has, idx
from lead_agent.agents.ppvvcc.scale import SCALES


def trust(s):
    """评价每条证据可用于证明什么。等级不代表模型概率，冲突保留在时间线。"""
    statuses = {m["ref"]: m["status"] for m in s["memory"]["mapping"]}
    levels = {}
    conflicts = {e["ref"] for e in s["verified"] if e["kind"] == "conflict"}
    for n, r in enumerate(s["context"]["evidence"], 1):
        ref = f"E{n}"
        if ref in s["audit"]["superseded"] or statuses.get(ref) == "conflict":
            level, reason = "D", "已被替代或身份冲突，不能用于评分"
        elif ref in conflicts or any(
            e["kind"] == "mismatch" and e["ref"] == ref for e in s["events"]
        ):
            level, reason = "D", "内容有争议，仅用于核对版本或项目归属"
        elif r["medium"] in ("image", "call", "reply") or has(
            r["quote"], "转述|听说|据说|转发|代为转达|他表示|她表示|对方说"
        ):
            level, reason = "C", "转述、混合说话人或附件，不能证明本人授权"
        elif r["role"] == "sales":
            level, reason = "C", "销售侧记录，仅可支持销售识别档"
        elif r["role"] in ("supporter", "power_supporter"):
            level, reason = "A", "已有角色依据的直接沟通，仍须逐档核实动作"
        elif r["source"] in ("manual", "meeting") and not r.get("author_contact_id"):
            level, reason = "C", "未核实发言人的手工记录或纪要"
        else:
            level, reason = "B", "直接沟通，身份或项目角色待核实"
        if r["medium"] == "voice" or r["source"] == "phone":
            reason += "，不能视作书面认可"
        levels[ref] = dict(
            level=level, reason=reason, evidence_id=r["id"], version=r["version"]
        )
    return {"trust": levels}


def signals(r):
    """用行为推断职能。收款意向、职称、数量和预算单独出现都不等于审批权。"""
    text = r["quote"]
    if has(
        text,
        "不.{0,3}同意|不认可|未确认|未批准|没有批准|没批准|不批准|没有同意|无权|待批准|未获|拟批准|考虑批准|不能批准|不负责|未经|待确认|未曾|拒绝|无权|不能决定|还没|尚未|暂不|撤回|作废|取消|转告|转发|他同意|他说|她说|如果|假如|能否批准|请批准|由.{1,12}决定",
    ):
        return []
    out = []
    if has(
        text,
        "我(?:本人)?(?:有权审批|负责.{0,6}(审批|决策)|是.{0,10}(审批人|决策人)|已?决定|已?批准)",
    ) and has(
        text,
        "我(?:本人)?(?:现已|已经|已|正式)?(?:批准|同意签署|同意签约|同意协同计划|同意评估计划)|(?:审批人|决策人)[，。]已批准",
    ):
        out.append(("审批决策", "本人明确表述决策权限和批准动作", "power_supporter"))
    if has(text, "我.{0,6}(同意|愿意|负责|可以).{0,10}(引荐|促成|推动|安排.{0,6}评审)"):
        out.append(("项目推动", "主动推动评审或引荐", "supporter"))
    if has(
        text,
        "(我|我们).{0,10}(安排|组织|申请|负责|同意).{0,8}(测试|试点|试用|试验)|我.{0,6}(确认|认可|同意).{0,10}(构想|设计|方案)",
    ):
        out.append(("试验或方案协作", "主动安排试验或确认解决方案", "supporter"))
    if has(
        text,
        "我.{0,6}(付|打|交).{0,4}定金|请.{0,5}(发合同|排产|安排发货)|我.{0,8}(安排采购|下单|负责采购)",
    ):
        out.append(("采购经办", "提出下单、发货或付款安排，尚不能证明审批权", None))
    if has(text, "(预算|经费).{0,8}(上限|万元|元|万块)|公司.{0,8}给.{0,10}块钱"):
        out.append(("预算沟通", "提供预算或费用范围，不等于有批准权限", None))
    if has(text, "(合同|条款|违约|乙方|甲方)") and has(
        text, "增加|修改|删除|补充|改成|要求"
    ):
        out.append(("合同协调", "提出合同条款调整", None))
    if has(
        text,
        "我.{0,8}(需要|希望|建议|考虑|可以考虑)|请.{0,8}(改成|调整|增加)|做成.{0,10}[0-9]|需要.{1,8}(设备|配置|配件|加高|改造)",
    ):
        out.append(("需求提出", "提出具体需求或现场调整建议", None))
    return out


def extra_events(ref, r):
    """仅补充可逐字定位的直接动作。不能根据推断角色生成原文中没有的事实。"""
    txt = r["quote"]
    if len(txt) > 550:
        return []
    events = []
    for dim, kind, condition in [
        ("P2", "approval", "批准.{0,8}(合同|签约|签署)|同意签署合同|同意签约"),
        ("P2", "introduction", "我.{0,6}(愿意|同意|可以|负责).{0,8}引荐"),
        (
            "V1",
            "need",
            "(希望|需要|计划|要求|想要).{1,20}(方案|设备|功能|产品|改造|调整|加高|实现|功能|安装)",
        ),
        ("V1", "solution", "(确认|认可|同意).{0,12}(方案|构想|设计)"),
        (
            "P1",
            "pain",
            "(存在|经常|一直|现在|每次|目前|最近).{0,22}(亏损|出错|错发|不够|剩料|积压|缺料|浪费|抢得|故障|超标)",
        ),
        ("V2", "loss", "(成本|损失|亏损|返工费).{0,10}(万元|元)"),
    ]:
        if has(txt, condition):
            events.append(
                dict(
                    ref=ref,
                    dimension=dim,
                    kind=kind,
                    quote=txt,
                    topic="原文动作",
                    prior="",
                )
            )
    return events


def infer_roles(s):
    """按商机内已核实联系人或账号聚合。没有稳定标识时只看本条，绝不按显示名合并。"""
    groups = {}
    decisions = s.get("role_decisions", [])
    handled = {ref for item in decisions for ref in item["refs"]}
    handled.update(s.get("memory", {}).get("profiles", {}).get("suppressed", []))
    for n, r in enumerate(s["context"]["evidence"], 1):
        ref = f"E{n}"
        if s["trust"][ref]["level"] != "B" or ref in handled:
            continue
        key = (
            ("contact", r["author_contact_id"])
            if r.get("author_contact_id")
            else ("account", r["identity_key"])
            if r.get("identity_key")
            else ("single", ref)
        )
        groups.setdefault(key, []).append((ref, r))
    proposals = []
    for items in groups.values():
        actions = []
        refs = set()
        possible = None
        for ref, r in items:
            for kind, why, role in signals(r):
                actions.append(dict(ref=ref, function=kind, reason=why))
                refs.add(ref)
                if role and possible != "power_supporter":
                    possible = role
        # 跨项目不会自动转正。只在本项目另有独立的可复核原话时补充角色假设。
        hints = (
            [
                h
                for h in s["memory"].get("profiles", {}).get("hints", [])
                if any(h["ref"] == ref for ref, _ in items)
            ]
            if "memory" in s
            else []
        )
        if hints and not possible:
            current_refs = {ref for ref, _ in items}
            relevant = next(
                (
                    e
                    for e in s["verified"]
                    if e["ref"] in current_refs
                    and e["kind"]
                    in ("pain", "cause", "need", "loss", "solution", "introduction")
                ),
                None,
            )
            if relevant:
                possible = "supporter"
                actions.append(
                    dict(
                        ref=relevant["ref"],
                        function="同客户其他商机",
                        reason="其他项目有支持记录，需重新核实本项目身份和立场",
                    )
                )
        if not actions:
            continue
        # 只有经办动作和独立需求/履约协作同时出现才假设其可能推动本项目。
        kinds = {a["function"] for a in actions}
        if (
            not possible
            and len(refs) > 1
            and "采购经办" in kinds
            and "需求提出" in kinds
        ):
            possible = "supporter"
        related = [
            {"ref": ref, "kind": e["kind"]}
            for ref, _ in items
            for e in s["verified"]
            if e["ref"] == ref
            and e["kind"] in ("pain", "cause", "need", "loss", "solution")
        ]
        if (
            not possible
            and "需求提出" in kinds
            and len({e["ref"] for e in related if e["kind"] in ("pain", "cause")}) >= 2
        ):
            possible = "supporter"
            actions.append(
                dict(
                    ref=next(
                        e["ref"] for e in related if e["kind"] in ("pain", "cause")
                    ),
                    function="现场反馈",
                    reason="多次反馈试用问题并提出需求，仍须确认是否支持项目",
                )
            )
        proposals.append(
            dict(
                key=actions[0]["ref"],
                contact_id=items[0][1].get("author_contact_id"),
                role=possible,
                actions=actions,
                refs=[ref for ref, _ in items],
                check="核实本人身份、审批权限及适用时间"
                if possible == "power_supporter"
                else "核实本人身份、是否支持并实际推动本项目",
            )
        )
    return {"proposals": proposals}


def dual(s):
    """对每项假设复用同一量表。候选分不修改正式维度、总分、GAP、计划或原始角色。"""
    dims = {d["key"]: d["score"] for d in s["analysis"]["dimensions"]}
    pending = {k: None for k in dims}
    ranks = {}
    rows = s["context"]["evidence"]
    conflicts = {e["dimension"] for e in s["verified"] if e["kind"] == "conflict"}
    if not s["audit"]["holds"]:
        for proposal in s["proposals"]:
            role = proposal["role"]
            if not role:
                continue
            for ref in proposal["refs"]:
                r = rows[idx(ref) - 1]
                if has(
                    r["quote"],
                    "未批准|没有批准|未同意|不认可|未认可|没有确认|未确认|转告|不负责|拒绝|尚未|不同意|无权|不批准|如果|他同意|他说|她说",
                ):
                    continue
                for event in s["verified"] + extra_events(ref, r):
                    dim = event["dimension"]
                    if event["ref"] != ref or dim == "C1" or dim in conflicts:
                        continue
                    if (
                        dim == "P2"
                        and event["kind"]
                        in ("approval", "participation", "joint_plan", "introduction")
                        and not any(
                            act["ref"] == ref
                            and act["function"] in ("审批决策", "项目推动")
                            for act in proposal["actions"]
                        )
                    ):
                        continue
                    if event["kind"] in ("pain", "cause") and not has(
                        event["quote"],
                        "不够|亏|痛点|错发|问题|困难|成本|损失|剩料|抢得|不足|故障|浪费|积压|超标|过多|错误|失败|太高",
                    ):
                        continue
                    value = grade(event, {**r, "role": role})
                    if not value or (dims[dim] is not None and value <= dims[dim]):
                        continue
                    # 同一档优先选信息更完整的原话，再按新近程度排序。
                    rank = (
                        value,
                        len(event["quote"]) >= 12,
                        len(event["quote"]) >= 25,
                        -idx(ref),
                    )
                    if dim in ranks and ranks[dim] >= rank:
                        continue
                    ranks[dim] = rank
                    pending[dim] = dict(
                        score=value,
                        ref=ref,
                        evidence_id=r["id"],
                        version=r["version"],
                        proposal=proposal["key"],
                        required_role=role,
                        reason=SCALES[dim]["scale"][value],
                        quote=event["quote"],
                        action=event["kind"],
                        check=proposal["check"]
                        + (
                            "，并确认这是高优先级业务问题而非一般异议"
                            if dim == "P1"
                            else ""
                        ),
                    )
    reviewable = []
    for p in s["proposals"]:
        # 复核范围只包含行为和候选档位引用的记录，排除同账号的其他历史发言。
        cited = {a["ref"] for a in p["actions"]} | {
            x["ref"] for x in pending.values() if x and x["proposal"] == p["key"]
        }
        reviewable.append({**p, "refs": sorted(cited, key=idx)})
    return dict(
        verification=dict(
            verified=dims,
            pending=pending,
            roles=reviewable,
            levels=s["trust"],
            counts=dict(Counter(v["level"] for v in s["trust"].values())),
            decisions=s.get("role_decisions", []),
        )
    )
