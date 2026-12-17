"""复检日期共用协议。模型定位业务事项与日期，Python 从原话独立核对。"""

import re
import unicodedata
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DateClaim(BaseModel):
    """模型输出的单次日期引用，source 是本次请求内的短编号。"""

    model_config = ConfigDict(extra="forbid")
    source: str = Field(max_length=80)
    event: Literal["验收", "会议"]
    raw: str = Field(max_length=64)
    normalized: str = Field(max_length=10)


PROMPT = """
在 dates 中逐项提取原话明确的验收和会议日期。source 必须是回复 key 或活动 id（如 E1），event 只能是“验收”或“会议”，raw 逐字复制完整日期（含原文年份，省略时分），normalized 格式 YYYY-MM-DD，未说年份用 MM-DD。
例如“2026年12月5号验收”标准化为 2026-12-05，“7月8日开会”标准化为 07-08。日和号等价。
只引用本次答复、明确沿用的方案或匹配的活动，不使用消息时间、目标描述、推测或其他事项的日期。见面、会面、开会统一标注为“会议”。没有明确日期时 dates 返回 []。要求日期却只有“同意验收”、下周、月底、无效日历日期或冲突时不能通过。"""

DATE = r"(?<![\d年./-])(?:(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{4}(?P<sep>[-./])\d{1,2}(?P=sep)\d{1,2}(?!\d))"
EVENTS = {"验收": "验收", "会议": "会议|开会|会面|见面|约见|碰面"}
DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")


def numeric(text):
    """统一全角与中文数字，仅转换紧邻日期单位的数字。"""

    def convert(m):
        value = m[0].translate(DIGITS)
        if "十" in value:
            left, right = value.split("十", 1)
            return (left or "1") + (right or "0")
        return value

    return re.sub(
        r"[零〇一二三四五六七八九十]+(?=[年月日号])",
        convert,
        unicodedata.normalize("NFKC", text),
    )


def normalized(value):
    """不从消息时间填年份。无年份只校验月日，允许 02-29。"""
    nums = list(map(int, re.findall(r"\d+", value)))
    if len(nums) == 2:
        return date(2000, *nums).isoformat()[5:]
    return date(*nums).isoformat()


def required(criteria):
    """只强制明确要求日期的事项，保留可选条件。"""
    for event, pattern in EVENTS.items():
        for part in re.split(r"[，。；,;\n]", criteria):
            if re.search("无需|不要求|可选|不必", part) or (
                "或" in part
                and not re.search(
                    "或.{0,16}(?:确认|提供|明确|指定).*(?:日期|时间)", part
                )
            ):
                continue
            if re.search(
                rf"(?:{pattern})(?:的|具体|明确|安排|计划){{0,3}}(?:日期|时间|日程|日(?!志|常)|哪天)",
                part,
            ):
                yield event
                break


def claim_value(claim):
    """输出只能保留原文精度。模型自补的年份不进入核验结论。"""
    raw = re.search(DATE, numeric(claim["raw"]))
    value = claim["normalized"]
    if (
        raw
        and len(re.findall(r"\d+", raw[0])) == 2
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)
    ):
        return value[5:]
    return value


def check(event, sources, claims):
    """sources 仅含已获准引用的原话。claims=None 专供离线规则与初次定档。"""
    found = {}
    for key, quote in sources.items():
        for clause in re.split(r"[，。；,;！\n]", quote):
            if not re.search(EVENTS[event], clause):
                continue
            if any(re.search(p, clause) for k, p in EVENTS.items() if k != event):
                continue
            if re.search(
                r"待定|未确定|未确认|暂定|取消|尚未|推迟|另定|再定|[？?]", clause
            ):
                continue
            for match in re.finditer(DATE, numeric(clause)):
                try:
                    found[key, match[0]] = normalized(match[0])
                except ValueError:
                    return False, f"{event}日期无效，请核对年份、月份和天数。"
    if not found:
        return (
            False,
            f"请在同一句中给出明确的{event}日期，例如 7月20号{event}。不能用其他事项日期、下周或月底代替。",
        )
    if len(set(found.values())) > 1:
        return False, f"出现多个不同的{event}日期，请明确最终日期。"
    if claims is not None:
        relevant = [c for c in claims if c["event"] == event]
        if not relevant:
            return False, f"模型未提取到{event}日期，请核对原话和引用。"
        for c in relevant:
            key, raw = c["source"], c["raw"]
            # 模型有时保留“上午9点”等时分，只核对引用中唯一的日期。
            dates = list(re.finditer(DATE, numeric(raw)))
            value = found.get((key, dates[0][0])) if len(dates) == 1 else None
            if not value or raw not in sources[key]:
                return False, f"{event}日期无法对应到所引用的有效客户原话。"
            if value != claim_value(c):
                return False, f"模型标准化的{event}日期与原话不符，请核对 {raw}。"
        found = {(c["source"], c["raw"]): claim_value(c) for c in relevant}
    return True, "、".join(f"{key} · {value}" for (key, _), value in found.items())
