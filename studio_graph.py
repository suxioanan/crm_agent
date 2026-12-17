"""LangGraph 开发服务器入口。"""
from pathlib import Path

from lead_agent.agents.lead_discovery.studio import build_studio_graph

# 仅调试时加载，CLI 导出流程图和运行测试时不会在此处创建文件。
graph = build_studio_graph(Path(__file__).resolve().parent / "build/studio/samples.sqlite")
