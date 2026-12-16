from __future__ import annotations

import json
import logging


# 类似带结构化参数的 SLF4J 日志，将事件名称和附加字段序列化为一行 JSON。
def log_event(logger: logging.Logger, event: str, **fields: object) -> None:
    logger.info(
        json.dumps(
            {"event": event, **fields},
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
    )
