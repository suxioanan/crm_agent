from __future__ import annotations

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from lead_agent.models import TargetProfile
from lead_agent.providers import CandidateSource


class CandidateSearchInput(BaseModel):
    target_profile: TargetProfile
    max_results: int = Field(default=50, ge=1, le=50)


def create_candidate_search_tool(source: CandidateSource) -> StructuredTool:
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
