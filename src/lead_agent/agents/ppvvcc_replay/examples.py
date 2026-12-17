def example(operation):
    op = "10000000-0000-4000-8000-000000000001"
    contact = "20000000-0000-4000-8000-000000000001"
    review = None
    if operation != "ppvvcc":
        review = dict(
            id="T-1" if operation == "task_review" else "G-1",
            revision=1,
            target="确认会面" if operation == "task_review" else "确认试点",
            criteria="本人书面确认会面时间"
            if operation == "task_review"
            else "本人书面确认试点范围和验收日期",
            required_contact_id=contact,
        )
    return dict(
        tenant_id="demo-tenant",
        subject_id="sales-A",
        operation=operation,
        snapshot_id="SNAP-001",
        snapshot_version=1,
        as_of="2025-12-16T10:00:00+08:00",
        review=review,
        input=dict(
            opportunity=dict(
                id=op,
                name="老场温控改造",
                customer_name="模拟客户",
                stage_key="recommend_solution",
                stage_version=2,
                project_type="long",
            ),
            primary_contact=dict(name="陈工", id=contact, verified=True),
            evidence=[
                dict(
                    id="30000000-0000-4000-8000-000000000001",
                    opportunity_id=op,
                    source="wechat",
                    medium="text",
                    version=1,
                    author_contact_id=contact,
                    speaker="陈工",
                    role="supporter",
                    quote="我愿意帮你引荐周总。我确认12月17日上午9点与你见面，试点条件另议。",
                    occurred_at="2025-12-16T09:00:00+08:00",
                )
            ],
        ),
    )
