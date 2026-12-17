"""兼容原导入路径。实现已迁至 lead_agent.agents.lead_discovery.adapters.crm。"""
import sys
from importlib import import_module

sys.modules[__name__] = import_module("lead_agent.agents.lead_discovery.adapters.crm")
