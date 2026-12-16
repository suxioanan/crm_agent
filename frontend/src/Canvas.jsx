import React, { useEffect, useState, useRef } from "react";
import {
  ReactFlow,
  Handle,
  Background,
  MarkerType,
  Panel,
  useReactFlow,
  useViewport,
  useUpdateNodeInternals,
  Position,
} from "@xyflow/react";
import {
  Maximize,
  Minus,
  Plus,
  GitBranch,
  ListOrdered,
  SlidersHorizontal,
  ShieldCheck,
  CheckCircle2,
  Pause,
  LoaderCircle,
  AlertCircle,
  Play,
  Flag,
} from "lucide-react";
import { icons, fmt } from "./nodes";

export const customIcons = {
  condition: GitBranch,
  limit: ListOrdered,
  filter: SlidersHorizontal,
  quality: ShieldCheck,
};
export function metadata(graph, book, flow) {
  return flow.nodes.map((n) => {
    const index = graph.nodes.findIndex((m) => m.id === n.id);
    const base = index >= 0 ? graph.nodes[index] : book.rules[n.kind];
    let hint = base.tool;
    if (n.kind === "condition")
      hint = (n.metric === "count" ? "企业数量" : "最高分") + " ≥ " + n.value;
    if (n.kind === "filter") hint = "线索评分 ≥ " + n.value;
    if (n.kind === "limit") hint = "按评分取前 " + n.value + " 家";
    if (n.kind === "quality") hint = "置信度 ≥ " + n.value + "%";
    if (n.kind === "search") hint = "最多 " + flow.max_results + " 家";
    if (n.kind === "extract")
      hint = flow.model_policy === "offline" ? "离线抽取" : "按配置调用模型";
    return {
      ...base,
      ...n,
      index,
      Icon: icons[index] || customIcons[n.kind],
      hint,
      logic:
        n.kind === "condition"
          ? hint + " 时走满足分支，否则走不满足分支。"
          : index < 0
            ? hint + "。" + base.logic.split(" 本次阈值")[0]
            : base.logic,
    };
  });
}

function Step({ id, data: d }) {
  const update = useUpdateNodeInternals();
  useEffect(() => {
    update(id);
  }, [id, d.input, d.output, update]);
  const Icon = d.Icon;
  const condition = d.kind === "condition";
  return (
    <div className={"node stage " + d.phase + (d.chosen ? " active" : "")}>
      {d.index !== 0 && <Handle type="target" position={d.input} />}
      <div className="nodeHead">
        <i className={"icon c" + (d.index + 1)}>
          <Icon />
        </i>
        <strong>{d.title}</strong>
        {d.phase === "finish" ? (
          <CheckCircle2 className="success" />
        ) : d.phase === "pause" ? (
          <Pause className="amber" />
        ) : d.phase === "start" ? (
          <LoaderCircle className="spin" />
        ) : d.phase === "error" ? (
          <AlertCircle className="red" />
        ) : null}
      </div>
      <div className="fn">{d.id}</div>
      <div className="nodeFoot">
        <span>{d.hint}</span>
        {d.edit ? (
          d.index === 0 ? (
            <b>
              <Play /> 入口
            </b>
          ) : d.index === 6 ? (
            <b>
              <Flag /> 结束
            </b>
          ) : (
            <b>{d.rank}</b>
          )
        ) : (
          <b>
            {d.phase === "pause"
              ? "待审核"
              : d.phase === "finish"
                ? fmt(d.ms)
                : d.phase === "error"
                  ? "失败"
                  : d.phase === "start"
                    ? "运行中"
                    : d.phase === "skipped"
                      ? "未经过"
                      : "待执行"}
          </b>
        )}
      </div>
      {d.index !== 6 &&
        (condition ? (
          <>
            <Handle
              id="yes"
              type="source"
              position={d.output}
              style={{ top: "29%" }}
            />
            <Handle
              id="no"
              type="source"
              position={d.output}
              style={{ top: "78%", background: "#c98227" }}
            />
          </>
        ) : (
          <Handle type="source" id="next" position={d.output} />
        ))}
    </div>
  );
}
const types = { step: Step };
const direction = (a, b, otherwise) => {
  if (!b) return otherwise;
  if (Math.abs(a.x - b.x) > Math.abs(a.y - b.y))
    return a.x < b.x ? Position.Right : Position.Left;
  return a.y < b.y ? Position.Bottom : Position.Top;
};

export function arrange(flow) {
  const pending = new Set(flow.nodes.map((n) => n.id)),
    ordered = [];
  while (pending.size) {
    const ids = [...pending].filter(
      (id) => !flow.edges.some((e) => e.target === id && pending.has(e.source)),
    );
    if (!ids.length) {
      ordered.push(...pending);
      break;
    }
    for (const id of ids) {
      pending.delete(id);
      ordered.push(id);
    }
  }
  return {
    ...flow,
    nodes: ordered.map((id, i) => ({
      ...flow.nodes.find((n) => n.id === id),
      x: (Math.floor(i / 3) % 2 ? 2 - (i % 3) : i % 3) * 330,
      y: Math.floor(i / 3) * 195,
    })),
  };
}

// 同一个画布用于编排与运行。执行时只渲染任务绑定的快照，不允许修改连线。
export default function Canvas({
  flow,
  nodes,
  steps = {},
  selected,
  choose,
  change,
  add,
  openPicker,
  fitKey = 0,
  completed = false,
}) {
  const rf = useReactFlow(),
    view = useViewport(),
    ref = useRef();
  const [edge, selectEdge] = useState(null);
  const edit = !!change;
  const fit = () => rf.fitView({ padding: 0.12, maxZoom: 1.2, duration: 180 });
  useEffect(() => {
    const ob = new ResizeObserver(fit);
    ob.observe(ref.current);
    return () => ob.disconnect();
  }, []);
  useEffect(() => {
    const t = setTimeout(fit, 50);
    return () => clearTimeout(t);
  }, [fitKey, nodes.length]);
  const find = (id) => nodes.find((n) => n.id === id);
  const mapped = nodes.map((n, i) => {
    const prev = find(flow.edges.find((e) => e.target === n.id)?.source);
    const next = find(flow.edges.find((e) => e.source === n.id)?.target);
    const ev = steps[n.id];
    return {
      id: n.id,
      type: "step",
      // 首屏可能在节点测量完成前连续收到 Worker 事件。先给出与 .node 一致的尺寸。
      initialWidth: 236,
      initialHeight: 123,
      position: { x: n.x, y: n.y },
      data: {
        ...n,
        chosen: selected === n.id,
        edit,
        phase: ev?.kind || (completed ? "skipped" : ""),
        ms: ev?.ms,
        rank: String(i + 1).padStart(2, "0"),
        input: direction(n, prev, Position.Left),
        output:
          n.kind === "condition"
            ? next?.x < n.x
              ? Position.Left
              : Position.Right
            : direction(n, next, Position.Right),
      },
    };
  });
  const edges = flow.edges.map((e) => {
    const id = e.source + "-" + e.port;
    const branch = e.port !== "next";
    const visited =
      steps[e.source]?.kind === "finish" &&
      (!branch || steps[e.source]?.output?.branch_decision?.port === e.port);
    const color =
      edge === id
        ? "#df5053"
        : edit
          ? e.port === "no"
            ? "#c98227"
            : "#529b97"
          : visited
            ? "#0b9984"
            : "#b4c0cf";
    return {
      ...e,
      id,
      sourceHandle: e.port,
      type: "smoothstep",
      animated: visited && steps[e.target]?.kind === "start",
      label: branch ? (e.port === "yes" ? "满足" : "不满足") : "",
      labelStyle: { fill: color, fontWeight: 650 },
      style: {
        stroke: color,
        strokeWidth: 2,
        strokeDasharray: (!edit && !visited) || e.port === "no" ? "5 4" : "",
      },
      markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
    };
  });
  function placement(e) {
    const point = rf.screenToFlowPosition({ x: e.clientX, y: e.clientY });
    return { x: point.x - 118, y: point.y - 61 };
  }
  function pickAt(e) {
    if (!edit || !e.target.classList.contains("react-flow__pane")) return;
    e.preventDefault();
    selectEdge(null);
    openPicker(placement(e));
  }
  function connect(c) {
    if (!edit || c.source === c.target) return;
    const port = c.sourceHandle || "next";
    change({
      ...flow,
      edges: [
        ...flow.edges.filter((e) => e.source !== c.source || e.port !== port),
        { source: c.source, target: c.target, port },
      ],
    });
    selectEdge(null);
  }
  function remove() {
    change({
      ...flow,
      edges: flow.edges.filter((e) => e.source + "-" + e.port !== edge),
    });
    selectEdge(null);
  }
  return (
    <div
      className="diagram"
      onDoubleClick={pickAt}
      onContextMenu={pickAt}
      ref={ref}
      onDragOver={(e) => {
        if (edit) e.preventDefault();
      }}
      onDrop={(e) => {
        if (!edit) return;
        e.preventDefault();
        const kind = e.dataTransfer.getData("application/workflow");
        if (kind === "picker") openPicker(placement(e));
        else if (Object.hasOwn(customIcons, kind)) add(kind, placement(e));
      }}
    >
      <ReactFlow
        nodes={mapped}
        edges={edges}
        nodeTypes={types}
        fitView
        fitViewOptions={{ padding: 0.12, maxZoom: 1.2 }}
        minZoom={0.18}
        maxZoom={1.8}
        zoomOnDoubleClick={!edit}
        nodesDraggable={edit}
        nodesConnectable={edit}
        elementsSelectable={false}
        deleteKeyCode={null}
        onNodesChange={(changes) => {
          if (
            !edit ||
            !changes.some((c) => c.type === "position" && c.position)
          )
            return;
          change({
            ...flow,
            nodes: flow.nodes.map((n) => {
              const move = changes.find(
                (c) => c.type === "position" && c.id === n.id,
              );
              return move?.position ? { ...n, ...move.position } : n;
            }),
          });
        }}
        onConnect={connect}
        onNodeClick={(_, n) => {
          selectEdge(null);
          choose(n.id);
        }}
        onPaneClick={() => selectEdge(null)}
        onEdgeClick={(_, e) => edit && selectEdge(e.id)}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={18} color="#bacbdb" size={1.15} />
        {edit && edge && edges.some((e) => e.id === edge) && (
          <Panel position="top-center">
            <button className="outline red" onClick={remove}>
              删除选中连线
            </button>
          </Panel>
        )}
        {!edit && (
          <Panel position="top-left" className="legend">
            <span>
              <i />
              已完成
            </span>
            <span>
              <i />
              待审核
            </span>
            <span>
              <i />
              待执行
            </span>
          </Panel>
        )}
        <Panel position="bottom-right" className="zoom">
          <button title="缩小" onClick={() => rf.zoomOut()}>
            <Minus />
          </button>
          {Math.round(view.zoom * 100)}%
          <button title="放大" onClick={() => rf.zoomIn()}>
            <Plus />
          </button>
          <button title="适应画布" onClick={fit}>
            <Maximize />
          </button>
        </Panel>
      </ReactFlow>
    </div>
  );
}
