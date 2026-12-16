# 企业线索发现工作流

由 `lead-agent graph` 从运行图生成。虚线代表条件跳转，指向结束的捷径表示任务取消。

依次校验画像、搜索企业、提取事实、匹配画像、规则评分、保存审核项、等待人工审核。只有 extract 在配置启用时调用模型。没有候选时 human_review 直接返回。

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	validate_input(validate_input)
	search(search)
	extract(extract)
	match_profile(match_profile)
	score(score)
	persist_review_items(persist_review_items)
	human_review(human_review)
	__end__([<p>__end__</p>]):::last
	__start__ --> validate_input;
	extract -.-> __end__;
	extract -.-> match_profile;
	match_profile -.-> __end__;
	match_profile -.-> score;
	persist_review_items -.-> __end__;
	persist_review_items -.-> human_review;
	score -.-> __end__;
	score -.-> persist_review_items;
	search -.-> __end__;
	search -.-> extract;
	validate_input -.-> __end__;
	validate_input -.-> search;
	human_review --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
