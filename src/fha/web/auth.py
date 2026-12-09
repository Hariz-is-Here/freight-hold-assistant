import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

ROLES = ("ops", "supervisor", "admin")
SESSION_HOURS = 10
MAX_FAILURES = 5
LOCK_MINUTES = 15
MIN_PASSWORD = 12


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, base64.b64decode(salt)), stored)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def add_staff(conn, username: str, password: str, role: str, display_name: str = "") -> None:
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must be at least {MIN_PASSWORD} characters")
    conn.execute(
        "insert into staff (username, display_name, role, password_hash) values (%s, %s, %s, %s)",
        (username.strip().lower(), display_name, role, hash_password(password)),
    )


def sign_in(conn, username: str, password: str) -> str | None:
    row = conn.execute("select * from staff where username = %s and active", (username.strip().lower(),)).fetchone()
    now = datetime.now(timezone.utc)
    if row is None:
        hash_password(password)
        return None
    if row["locked_until"] and row["locked_until"] > now:
        return None
    if not check_password(password, row["password_hash"]):
        failures = row["failed_signins"] + 1
        locked = now + timedelta(minutes=LOCK_MINUTES) if failures >= MAX_FAILURES else None
        conn.execute("update staff set failed_signins = %s, locked_until = %s where id = %s", (0 if locked else failures, locked, row["id"]))
        return None
    conn.execute("update staff set failed_signins = 0, locked_until = null where id = %s", (row["id"],))
    token = secrets.token_urlsafe(32)
    conn.execute(
        "insert into sessions (token_hash, staff_id, csrf, expires_at) values (%s, %s, %s, %s)",
        (token_hash(token), row["id"], secrets.token_urlsafe(24), now + timedelta(hours=SESSION_HOURS)),
    )
    return token


def current(conn, token: str) -> dict | None:
    return conn.execute(
        "select s.id, s.username, s.display_name, s.role, x.csrf from sessions x join staff s on s.id = x.staff_id where x.token_hash = %s and x.expires_at > now() and s.active",
        (token_hash(token),),
    ).fetchone()


def sign_out(conn, token: str) -> None:
    conn.execute("delete from sessions where token_hash = %s", (token_hash(token),))


def audit(conn, actor: str, action: str, object_type: str = "", object_id: str = "", detail: dict | None = None) -> None:
    conn.execute(
        "insert into audit_log (actor, action, object_type, object_id, detail) values (%s, %s, %s, %s, %s)",
        (actor, action, object_type, object_id, Jsonb(detail or {})),
    )
