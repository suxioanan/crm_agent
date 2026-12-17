"""拆包后的入口、图定义和原导入路径回归。"""

from importlib import import_module
from importlib.resources import files

import pytest

from lead_agent.agent_registry import discover


def test_packaged_agents_register_once_and_load_examples():
    registry = discover()
    for code, (version, count) in {
        "customer_demand": (1, 11),
        "ppvvcc": (2, 33),
        "ppvvcc_replay": (1, 19),
        "quote_review": (2, 3),
    }.items():
        spec = registry[code]
        assert spec.cls.__module__ == f"lead_agent.agents.{code}.agent"
        assert spec.meta["version"] == version
        assert len(spec.graph["nodes"]) == count
        for example in spec.graph.get("examples", []):
            spec.parse(example)
    assert files("lead_agent.agents.ppvvcc").joinpath("pp_examples.json").is_file()
    assert len(registry["ppvvcc"].graph["examples"]) >= 2
    assert not {"lead_discovery", "ppvvcc_v1"}.intersection(registry)


@pytest.mark.parametrize(
    ("legacy", "package"),
    [
        ("graph", "lead_discovery.graph"),
        ("models", "lead_discovery.schemas"),
        ("ppvvcc", "ppvvcc_v1.graph"),
        ("pp_debug", "ppvvcc_v1.agent"),
        ("pp_review", "ppvvcc_v1.review"),
        ("workroom_graph", "ppvvcc.graph"),
        ("workroom_rules", "ppvvcc.rules"),
        ("cos_workroom", "ppvvcc.schemas"),
        ("inference", "ppvvcc.adapters.production"),
        ("production", "ppvvcc.adapters.runtime"),
        ("continuation", "ppvvcc.adapters.continuation"),
    ],
)
def test_legacy_module_alias(legacy, package):
    assert import_module("lead_agent." + legacy) is import_module(
        "lead_agent.agents." + package
    )


def test_replay_uses_production_graph():
    from lead_agent.agents.ppvvcc.adapters.production import ProductionAdapter
    from lead_agent.agents.ppvvcc.graph import build_graph
    from lead_agent.agents.ppvvcc_replay.agent import ReplayAgent

    live = build_graph(None, ProductionAdapter(None)).compile().get_graph()
    debug = ReplayAgent().build_graph().compile().get_graph()
    assert list(live.nodes) == list(debug.nodes)
    assert live.edges == debug.edges


def test_debug_graph_business_labels():
    agents = discover()
    for code, expected in {
        "customer_demand": {"有需求", "无需求", "确认", "驳回"},
        "quote_review": {"人工复核", "常规报价"},
    }.items():
        edges = agents[code].graph["edges"]
        assert {e["label"] for e in edges if e["conditional"]} == expected
    for code in ("customer_demand", "ppvvcc", "ppvvcc_replay"):
        labels = import_module("lead_agent.agents." + code).BRANCH_LABELS
        assert {(e["source"], e["target"]): e["label"]
                for e in agents[code].graph["edges"] if e["conditional"]} == {
            (start, end): text for start, targets in labels.items()
            for end, text in targets.items()
        }
