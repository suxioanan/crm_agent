from __future__ import annotations

from lead_agent.evaluation import evaluate_extraction, load_extraction_cases, write_evaluation_report
from lead_agent.llm import ModelUsage, StructuredGeneration
from lead_agent.models import ExtractedCandidateFacts


# 验证离线评测能同时报告事实抽取质量与模型用量。
def test_offline_extraction_evaluation_reports_quality_and_usage(tmp_path):
    # 依次返回指定样本的推理结果，保证评测可重复。
    class FixtureProvider:
        # 测试供应商标识，满足 ModelProvider 协议中的服务标识要求。
        provider_name = "fixture"
        # 模拟模型名称，供调用记录区分模型版本。
        model_name = "fixture-v1"

        # 将下一条待返回的样本位置重置到开头。
        def __init__(self):
            # 当前模拟响应在样本序列中的位置。
            self.index = 0

        # 构造带用量的响应，使评测逻辑可离线验证。
        def generate_structured_with_usage(self, *, system_prompt, user_prompt, response_model):
            assert "untrusted data" in system_prompt
            case = cases[self.index]
            self.index += 1
            expected = case.expected
            return StructuredGeneration(
                output=ExtractedCandidateFacts(
                    company_name=expected["normalized_name"],
                    normalized_name=expected["normalized_name"],
                    industry=expected["industry"],
                    location=None,
                    business_signals=[],
                    confidence=expected["confidence"],
                ),
                usage=ModelUsage(input_tokens=10, output_tokens=5, duration_ms=2),
            )

    cases = load_extraction_cases("tests/fixtures/extraction_cases.json")
    report = evaluate_extraction(cases, FixtureProvider())
    output = tmp_path / "eval" / "report.json"
    write_evaluation_report(report, output)

    assert report["sample_count"] == 2
    assert report["valid_count"] == 2
    assert report["metrics"]["normalized_name_exact_rate"] == 1
    assert report["metrics"]["industry_f1"] == 1
    assert report["metrics"]["input_tokens"] == 20
    assert report["metrics"]["output_tokens"] == 10
    assert output.exists()
