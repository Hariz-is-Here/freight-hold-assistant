import json
from datetime import datetime, timedelta
from pathlib import Path

DONE = ("Sent", "Rejected", "Closed")


def purge(conn, ticket_days: int, log_days: int, run_log: Path | None = None) -> dict[str, int]:
    ids = [r["id"] for r in conn.execute(
        "select id from tickets where status = any(%s) and updated_at < now() - make_interval(days => %s)", (list(DONE), ticket_days)
    )]
    counts = {}
    for table, column in (("ticket_changes", "ticket_id"), ("outbox", "ticket_id"), ("ticket_messages", "ticket_id"), ("tickets", "id")):
        counts[table] = conn.execute(f"delete from {table} where {column} = any(%s)", (ids,)).rowcount
    counts["unfiled customer messages"] = conn.execute(
        "delete from ticket_messages where ticket_id is null and sent_at < now() - make_interval(days => %s)", (ticket_days,)
    ).rowcount
    counts["model_cache"] = conn.execute("delete from model_cache where created_at < now() - make_interval(days => %s)", (log_days,)).rowcount
    counts["sessions"] = conn.execute("delete from sessions where expires_at < now()").rowcount
    conn.commit()
    if run_log is not None and run_log.exists():
        cutoff = datetime.now() - timedelta(days=log_days)
        lines = run_log.read_text(encoding="utf-8").splitlines()
        kept = [line for line in lines if _when(line) is None or _when(line) >= cutoff]
        counts["run log lines"] = len(lines) - len(kept)
        if counts["run log lines"]:
            run_log.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    return counts


def _when(line: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(json.loads(line)["time"])
    except (ValueError, KeyError, TypeError):
        return None
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when
