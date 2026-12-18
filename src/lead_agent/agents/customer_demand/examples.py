"""仅使用虚构商机。编号固定，便于对照工作台逐条检查。"""


def sample():
    rows = [
        ("customer", "text", "最近猪舍里面温度太高了。"),
        ("sales", "text", "目前是使用什么设备降温的？"),
        ("customer", "voice", "现在还是人工控制，效果不太好。"),
        ("customer", "image", "猪舍内部温度显示38℃。"),
        ("customer", "text", "想采购一批智能温控设备。"),
        ("sales", "text", "预计需要多少台？"),
        ("customer", "text", "第一批先采购200台。"),
        ("customer", "text", "预算大概30万元。"),
        ("customer", "text", "希望2027年1月20号前交付。"),
    ]
    return {
        "opportunity_id": "OPP-001",
        "customer_name": "示例养殖集团",
        "messages": [
            {
                "id": f"E{i}",
                "speaker": "陈经理" if role == "customer" else "销售小林",
                "role": role,
                "message_type": kind,
                "content": content,
                "occurred_at": f"2026-12-17T09:{i:02d}:00+08:00",
            }
            for i, (role, kind, content) in enumerate(rows, 1)
        ],
    }
