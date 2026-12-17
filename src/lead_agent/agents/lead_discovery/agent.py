"""企业线索沿用任务队列及 CRM 审批入口。"""

from .graph import SCHEMA_VERSION, build_discovery_graph

GRAPH_REGISTRY = {"lead_discovery": build_discovery_graph}
CURRENT_SCHEMA_VERSION = SCHEMA_VERSION
