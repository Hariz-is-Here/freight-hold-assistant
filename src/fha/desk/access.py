def can_work_on(user: dict, ticket: dict) -> bool:
    if user["role"] == "supervisor":
        return True
    return user["role"] == "ops" and ticket["assigned_to"] in (None, user["id"])


def visible_sql(user: dict) -> tuple[str, tuple]:
    if user["role"] == "supervisor":
        return "true", ()
    if user["role"] == "ops":
        return "(t.assigned_to is null or t.assigned_to = %s)", (user["id"],)
    return "false", ()
