"""在模型直接判通过的情况下验证日期与证据边界。"""

import pytest

from lead_agent import review_dates
from lead_agent.agents.ppvvcc_replay import example
from lead_agent.pp_review import conditions
from lead_agent.workroom_review import evaluate


def claim(raw="2026年12月5号", normalized="2026-12-05", source="E1", event="验收"):
    return dict(raw=raw, normalized=normalized, source=source, event=event)


@pytest.mark.parametrize(
    "raw,iso",
    [
        ("2026年12月5号", "2026-12-05"),
        ("2026年12月5日", "2026-12-05"),
        ("2026/12/05", "2026-12-05"),
        ("2026-12-5", "2026-12-05"),
        ("二〇二六年十二月五号", "2026-12-05"),
        ("十二月十五日", "12-15"),
        ("2028年2月29号", "2028-02-29"),
        ("１２月５号", "12-05"),
    ],
)
def test_p2(raw, iso):
    reply = dict(key="R5", quote=f"本人确认试点温度上限26度与验收日期{raw}")
    for dates in (None, [claim(raw, iso, "R5")]):
        checks = conditions("P2", reply, dates=dates)
        assert all(c["passed"] for c in checks)
        assert iso in checks[-1]["reason"]


@pytest.mark.parametrize(
    "text,dates",
    [
        ("2026年12月5号开会，月底验收", [claim()]),
        ("2026年2月29号验收", [claim("2026年2月29号", "2026-02-28")]),
        ("2026年12月5号验收", [claim(normalized="2026-12-06")]),
        ("12月5号验收", [claim("12月5号", "2026-12-06")]),
        ("同意验收", [claim()]),
        ("同意验收，日期下周定", []),
        ("2026年12月5号验收", [claim(source="E2")]),
        ("2026年12月5号验收", [claim(event="会议")]),
        ("2026年12月5号验收", []),
        ("2026年12月5号或12月8号验收", [claim()]),
    ],
)
def test_no_false_pass(text, dates):
    assert not review_dates.check("验收", {"E1": text}, dates)[0]


def test_meeting_and_acceptance():
    sources = {"E1": "12月17日上午9点与你见面，12月20日验收"}
    claims = [
        claim("12月17日上午9点", "12-17", event="会议"),
        claim("12月20日", "12-20"),
    ]
    assert review_dates.check("会议", sources, claims)[0]
    assert review_dates.check("验收", sources, claims)[0]
    assert not list(review_dates.required("确认验收日期或提交验收单"))


@pytest.mark.parametrize("kind", ["task_review", "gap_review"])
@pytest.mark.parametrize(
    "bad", ["wrong_date", "not_trusted", "wrong_person", "missing", "valid"]
)
def test_v2_guard(kind, bad):
    req = example(kind)
    row = req["input"]["evidence"][0]
    row["quote"] = "本人确认试点温度上限26度与验收日期2026年12月5号"
    target = {**req["review"], "criteria": "本人确认验收日期"}
    if bad == "wrong_person":
        target["required_contact_id"] = "someone-else"

    class Positive:
        def generate_structured(self, *, system_prompt, user_prompt, response_model):
            assert "normalized" in system_prompt
            return response_model(
                outcome="ready_for_confirmation",
                summary="同意",
                matched_evidence_ids=["E1"],
                missing=[],
                dates=[]
                if bad == "missing"
                else [
                    claim(
                        normalized="2026-12-06" if bad == "wrong_date" else "2026-12-05"
                    )
                ],
            )

    out = evaluate(
        Positive(),
        req["input"]["opportunity"],
        target,
        [row],
        kind,
        set() if bad == "not_trusted" else {row["id"]},
    )
    if bad == "valid":
        assert out["verified_dates"]["验收"][0]["evidence_id"] == row["id"]
        assert out["outcome"] == "ready_for_confirmation"
    else:
        assert out["outcome"] == "needs_evidence"
        assert any("验收日期" in item for item in out["missing"])


def test_inferred_year_is_discarded():
    item = claim("12月30日", "2025-12-30")
    ok, detail = review_dates.check("验收", {"E1": "12月30日验收"}, [item])
    assert ok and detail == "E1 · 12-30"
    assert review_dates.claim_value(item) == "12-30"
