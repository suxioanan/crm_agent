from __future__ import annotations

from lead_agent.evaluation import evaluate_extraction, load_extraction_cases, write_evaluation_report
from lead_agent.llm import ModelUsage, StructuredGeneration
from lead_agent.models import ExtractedCandidateFacts


def test_offline_extraction_evaluation_reports_quality_and_usage(tmp_path):
    class FixtureProvider:
        provider_name = "fixture"
        model_name = "fixture-v1"

        def __init__(self):
            self.index = 0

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
