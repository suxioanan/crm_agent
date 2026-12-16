import React, { useState } from "react";
import { X, Play, ShieldCheck } from "lucide-react";

export default function Launch({ close, graph, start, locked, choice }) {
  const [industry, I] = useState("制造业、物流"),
    [region, R] = useState("上海、江苏"),
    [exclude, E] = useState(""),
    [model, M] = useState(
      Boolean(graph.model && choice.flow.model_policy !== "offline"),
    );
  const split = (x) =>
    x
      .split(/[,，、]/)
      .map((t) => t.trim())
      .filter(Boolean);
  return (
    <div
      className="shade"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          start({
            profile: {
              industry: split(industry),
              regions: split(region),
              excluded_industries: split(exclude),
            },
            model,
          });
        }}
      >
        <div className="row">
          <h2>测试运行 · 企业线索发现</h2>
          <button type="button" onClick={close} aria-label="关闭">
            <X />
          </button>
        </div>
        <p>
          <b>
            {choice.version ? "已发布 V" + choice.version : "当前草稿快照"} ·{" "}
            {choice.flow.nodes.length} 个节点
          </b>
          <br />
          Worker
          将从两家样本企业中搜索、提取事实、匹配画像并评分，按流程规则生成待审核候选。审核使用模拟
          CRM，不读取云客消息。多个条件用顿号分隔。
        </p>
        <label>
          目标行业
          <input
            required
            value={industry}
            onChange={(e) => I(e.target.value)}
          />
        </label>
        <label>
          目标地区
          <input
            value={region}
            placeholder="留空表示不限地区"
            onChange={(e) => R(e.target.value)}
          />
        </label>
        <label>
          排除行业
          <input
            value={exclude}
            placeholder="可选，优先于目标行业"
            onChange={(e) => E(e.target.value)}
          />
        </label>
        {graph.model && choice.flow.model_policy !== "offline" ? (
          <label className="model">
            <input
              type="checkbox"
              checked={model}
              onChange={(e) => M(e.target.checked)}
            />
            调用 {graph.model}，将发送样本并可能产生费用
          </label>
        ) : (
          <div className="notice">
            <ShieldCheck />
            离线模式 · 直接使用样本事实，不调用模型
          </div>
        )}
        <div className="actions">
          <button type="button" onClick={close}>
            取消
          </button>
          <button
            className="primary"
            disabled={locked || !split(industry).length}
          >
            <Play />
            开始运行
          </button>
        </div>
      </form>
    </div>
  );
}
