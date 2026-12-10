from contextlib import contextmanager
from importlib import resources

import psycopg
from psycopg.rows import dict_row

from fha.settings import Settings

LOCAL_TIME = "Asia/Kuala_Lumpur"


def connect(config: Settings) -> psycopg.Connection:
    return psycopg.connect(config.database_url, row_factory=dict_row, connect_timeout=10, options=f"-c timezone={LOCAL_TIME}")


@contextmanager
def transaction(config: Settings):
    with connect(config) as conn:
        with conn.transaction():
            yield conn


def migrations() -> list[tuple[str, str]]:
    folder = resources.files("fha.db") / "migrations"
    files = sorted((f.name, f.read_text(encoding="utf-8")) for f in folder.iterdir() if f.name.endswith(".sql"))
    return files


def upgrade(config: Settings) -> list[str]:
    applied_now = []
    with connect(config) as conn:
        conn.execute("create table if not exists schema_migrations (name text primary key, applied_at timestamptz not null default now())")
        conn.commit()
        done = {row["name"] for row in conn.execute("select name from schema_migrations")}
        for name, sql in migrations():
            if name in done:
                continue
            with conn.transaction():
                conn.execute(sql)
                conn.execute("insert into schema_migrations (name) values (%s)", (name,))
            applied_now.append(name)
    return applied_now
