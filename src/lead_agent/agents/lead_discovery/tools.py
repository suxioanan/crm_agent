from __future__ import annotations

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from lead_agent.agents.lead_discovery.adapters.providers import CandidateSource
from lead_agent.agents.lead_discovery.schemas import TargetProfile


# LangChain 工具的参数 DTO，在实际查询前校验画像和条数上限。
class CandidateSearchInput(BaseModel):
    # 供数据源查询的目标企业画像。
    target_profile: TargetProfile
    # 单次搜索条数，限制在 1 到 50 之间。
    max_results: int = Field(default=50, ge=1, le=50)


# 工具工厂，将指定数据源、参数类型和工具说明包装为可调用的 StructuredTool。
def create_candidate_search_tool(source: CandidateSource) -> StructuredTool:
    # 闭包保留外层传入的数据源，将调用参数转换为画像对象后执行企业搜索。
    def search_candidates(
        target_profile: TargetProfile,
        max_results: int = 50,
    ) -> list[dict]:
        """Search the configured candidate source for companies matching an ICP."""
        profile = TargetProfile.model_validate(target_profile)
        return source.search(profile, max_results=max_results)

    return StructuredTool.from_function(
        func=search_candidates,
        name="candidate_search",
        description=(
            "Search the configured company data source using a structured target profile. "
            "Returns candidate records with source evidence."
        ),
        args_schema=CandidateSearchInput,
    )
