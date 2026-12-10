from __future__ import annotations

import json
import logging


def log_event(logger: logging.Logger, event: str, **fields: object) -> None:
    logger.info(
        json.dumps(
            {"event": event, **fields},
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
    )
