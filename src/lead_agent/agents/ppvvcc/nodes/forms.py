"""人工交互字段、条件显示与 LangGraph 暂停协议。"""

from langgraph.types import interrupt


def choice(title, options):
    return {"type": "string", "title": title, "enum": options, "x-explicit": True}


def ask(title, body, fields, *, exit_action=None):
    """退出操作与业务字段互斥，不能用退出按钮绕过必填校验后继续执行。"""
    required = [
        k for k in fields if k != "fallback" and not fields[k].get("x-optional")
    ]
    schema = dict(type="object", properties=fields, additionalProperties=False)
    if exit_action:
        schema.update(
            {
                "properties": {
                    **fields,
                    "action": {
                        "type": "string",
                        "const": exit_action,
                        "x-widget": "hidden",
                    },
                },
                "if": {"required": ["action"]},
                "then": {"maxProperties": 1},
                "else": {"required": required},
                "x-exit": exit_action,
            }
        )
    else:
        schema["required"] = required
    return interrupt(dict(title=title, **body), response_schema=schema)
