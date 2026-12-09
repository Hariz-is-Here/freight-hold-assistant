import json
from datetime import datetime, timedelta

from fha.privacy.retention import purge


class Nothing:
    rowcount = 0

    def __iter__(self):
        return iter([])


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        return Nothing()

    def commit(self):
        pass


def test_purge_keeps_recent_run_log_lines_and_spares_open_tickets(tmp_path):
    log = tmp_path / "runs.jsonl"
    old = (datetime.now() - timedelta(days=120)).isoformat(timespec="seconds")
    new = (datetime.now() - timedelta(days=5)).isoformat(timespec="seconds")
    log.write_text(json.dumps({"time": old, "task": "a"}) + "\n" + json.dumps({"time": new, "task": "b"}) + "\nnot json\n", encoding="utf-8")
    conn = Conn()
    removed = purge(conn, 365, 90, log)
    assert removed["run log lines"] == 1
    assert '"task": "b"' in log.read_text(encoding="utf-8") and "not json" in log.read_text(encoding="utf-8")
    assert "status = any(%s)" in conn.sql[0]
