"""把编译图中的正常路径和提前终止分支转换为可离线打开的中文节点说明。"""

from html import escape

from langgraph.graph import END, START

# 业务释义与节点 ID 对齐。连线和顺序由编译图提供。
NOTES = {
    "validate_input": (
        "校验客户画像",
        "Pydantic",
        "行业、地区、排除行业",
        "检查任务是否取消或超时，再校验画像。至少需要一个行业。",
        "target_profile · schema_version",
        "目标为上海、江苏的制造业或物流企业。",
    ),
    "search": (
        "搜索候选企业",
        "LangChain Tool",
        "target_profile",
        "普通查询最多返回 50 家。若指定域名，改用 enrich 仅补查一家企业。",
        "candidates",
        "样本源返回示例智造科技有限公司和示例物流网络有限公司。",
    ),
    "extract": (
        "提取企业事实",
        "可选模型",
        "candidates · 来源证据",
        "先按域名去重，合并链接与观察时间不同的证据。启用模型时先查抽取缓存，未命中才调用模型。官网和证据始终从原始资料回填。",
        "candidates · 原键更新",
        "智造企业招聘供应链系统产品负责人，物流企业新增区域仓配中心。Studio 样本直接使用来源事实。",
    ),
    "match_profile": (
        "匹配客户画像",
        "规则筛选",
        "target_profile + candidates",
        "先检查排除行业，再看目标行业是否有交集，最后匹配地区。",
        "matched_candidates",
        "两家均命中。将地区改为上海后只剩智造企业。",
    ),
    "score": (
        "计算线索评分",
        "确定性规则",
        "matched_candidates",
        "画像 30 分，业务信号 30 分，置信度乘 25 后取整，来源证据最多 15 分。总分达到 85 分为 A。",
        "scored_candidates",
        "智造企业置信度 0.86，得 97 分。物流企业置信度 0.78，得 95 分。",
    ),
    "persist_review_items": (
        "保存审核快照",
        "业务事务",
        "scored_candidates · task_id",
        "在租户内按企业域名复用商机，写入 opportunities、review_items 和 source_observations。无匹配企业时任务直接完成。",
        "review_item_ids · status",
        "两条审核项进入 WAITING_REVIEW，分别保留本轮候选与评分。",
    ),
    "human_review": (
        "人工审核与恢复",
        "interrupt",
        "review_item_ids",
        "无审核项直接返回。有记录时暂停并保存检查点。业务服务核对所有审核决定后发送恢复命令，CRM 命令由 Worker 另行处理。",
        "review_complete",
        "Studio 中提交恢复值 {&quot;review_complete&quot;: true} 可模拟放行，实际审批应走业务 API。",
    ),
}


# 沿唯一的非取消路径遍历。若以后新增业务分支，拒绝输出容易误导的单线图。
def render_html(graph, mermaid: str) -> str:
    current = START
    seen = set()
    nodes = []
    while current != END:
        if current in seen:
            raise ValueError("Cycle detected. Export Mermaid instead.")
        seen.add(current)
        destinations = {e.target for e in graph.edges if e.source == current}
        if current != START:
            title, tool, source, rule, output, sample = NOTES[current]
            branch = (
                '<span class="cancel">取消 → 结束</span>'
                if len(destinations) > 1 and END in destinations
                else ""
            )
            i = len(nodes) + 1
            nodes.append(f"""
            <section>
              <button onclick="pick(this)" aria-pressed="false"><b>0{i}</b>
                <span>{title}<code>{current}</code></span></button>{branch}
              <article hidden><small>节点 0{i}　/　{tool}</small><h2>{title}</h2>
              <code>graph.py　·　{current}</code>
              <h3>输入</h3><p>{source}</p><h3>处理逻辑</h3><p>{rule}</p>
              <h3>输出</h3><p>{output}</p><aside><strong>样本演示</strong><p>{sample}</p></aside></article>
            </section>""")
        if not destinations:
            raise ValueError("Disconnected graph")
        (current,) = destinations - {END} or {END}
    return (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>企业线索发现 · LangGraph</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f2f6fa;color:#16354b;font:15px/1.65 "Microsoft YaHei",sans-serif}
header{background:#102e45;color:white;padding:25px max(5%,calc(50% - 510px))}
h1,h2,p{margin:0}h1{font-size:26px}header p{color:#afcbdc;margin-top:5px}
main,details{width:min(1020px,94%);margin:22px auto}main{display:grid;grid-template-columns:46% 54%;align-items:start}
nav{padding:0 0 0 4%}section{position:relative;padding:9px 0}
section:before,section:after{position:absolute;left:32%;color:#6f8fa3;content:"↓";top:-12px}
section:after{display:none}section:last-child:after{display:block;top:auto;bottom:-12px}
button,article{background:white;border:1px solid #d4e1eb;border-radius:12px;color:inherit}
button{cursor:pointer;display:flex;align-items:center;text-align:left;width:68%;padding:9px 12px;line-height:1.4;font-family:inherit;font-size:16px;font-weight:bold}
button[aria-pressed=true]{outline:2px solid #08776d;background:#e3f5f0}
b{color:#08776d;padding-right:13px}code{display:block;font:13px/1.5 Consolas,monospace;color:#507089;overflow-wrap:anywhere}
.cancel{position:absolute;left:70%;top:35%;font-size:12px;color:#85512e;border-left:2px dashed #c8a37d;padding-left:7px}
em{display:block;width:68%;text-align:center;font:14px/32px sans-serif;color:#375d72}
#panel{position:sticky;top:16px}article{padding:28px;box-shadow:0 5px 24px #1c406009}
small,h3{color:#08776d;font-size:14px;font-weight:bold}h2{font-size:25px;margin:6px 0}
h3{margin:18px 0 4px}aside{margin-top:22px;padding:16px;background:#eef5fc;border-radius:8px}
summary{cursor:pointer}pre{overflow:auto;background:white;padding:15px}
@media(max-width:760px){main{display:block}article{margin:10px 0;padding:15px}#panel{display:none}button{width:72%}.cancel{left:74%}}
</style><header><h1>企业线索发现工作流</h1><p>LangGraph　/　点击节点查看输入、处理逻辑与输出　·　内置样本，非实时运行记录</p></header>
<main><nav><em>开始</em>"""
        + "".join(nodes)
        + """<em>结束</em></nav><div id="panel" aria-live="polite"></div></main>
<details><summary>查看编译图导出的 Mermaid 源码</summary><pre>"""
        + escape(mermaid)
        + """</pre></details>
<script>
function pick(btn){
 document.querySelectorAll('nav button').forEach(b=>{b.setAttribute('aria-pressed',String(b===btn));b.parentElement.querySelector('article').hidden=b!==btn});
 const card=btn.parentElement.querySelector('article'),panel=document.getElementById('panel');
 panel.replaceChildren(card.cloneNode(true));card.hidden=!matchMedia('(max-width:760px)').matches
}
pick(document.querySelector('button'));
matchMedia('(max-width:760px)').onchange=()=>pick(document.querySelector('[aria-pressed=true]'))
</script></html>"""
    )
