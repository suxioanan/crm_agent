"""追加式执行轨迹和评测摘要。旧节点轨迹保留在原始快照中。"""

import json

from alembic import op
from sqlalchemy import select

from lead_agent.schema import business_schema

revision = "0006"
down_revision = "0005"


def upgrade():
    conn = op.get_bind()
    meta = business_schema(conn.dialect.name != "sqlite")
    for name in ("studio_step", "studio_evaluation"):
        meta.tables[name].create(conn, checkfirst=True)
    for table in meta.tables.values():
        for index in table.indexes:
            if index.name.startswith("ix_perf_"):
                index.create(conn, checkfirst=True)
    jobs = meta.tables["studio_job"]
    summary = meta.tables["studio_evaluation"]
    last = ""
    while True:
        rows = (
            conn.execute(
                select(jobs.c.id, jobs.c.tenant_id, jobs.c.created, jobs.c.payload)
                .where(
                    jobs.c.id > last,
                    jobs.c.payload.like('%"evaluation"%'),
                    ~select(summary.c.job_id)
                    .where(summary.c.job_id == jobs.c.id)
                    .exists(),
                )
                .order_by(jobs.c.id)
                .limit(20)
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        last = rows[-1]["id"]
        for row in rows:
            try:
                data = json.loads(row["payload"])
                if not isinstance(data, dict) or not isinstance(
                    data.get("evaluation"), dict
                ):
                    continue
                value = data.get("result", data.get("error", ""))
                text = (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False)
                )
                detail = {
                    **data["evaluation"],
                    "external": data.get("external", False),
                    "actual": text[:800],
                }
                encoded = json.dumps(detail, allow_nan=False)
            except (TypeError, ValueError, RecursionError):
                continue
            conn.execute(
                summary.insert().values(
                    job_id=row["id"],
                    tenant_id=row["tenant_id"],
                    created=row["created"],
                    detail=encoded,
                )
            )


def downgrade():
    raise RuntimeError("Restore a backup to retain step history")
