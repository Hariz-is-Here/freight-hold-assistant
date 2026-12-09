import re

from fha.desk.telegram import Telegram, TelegramError
from fha.privacy.vault import Vault

TOKEN_RE = re.compile(r"\[[A-Z_]+(?:_[A-Z0-9]+)?\]")


def why_blocked(conn, row: dict) -> str:
    link = conn.execute("select party_id from chat_links where chat_token = %s and active", (row["chat_token"],)).fetchone()
    if not link:
        return "the chat is no longer linked to a customer"
    if link["party_id"] != row["party_id"]:
        return "the chat is now linked to a different customer"
    if row["job_no"]:
        owner = conn.execute("select customer from jobs where job_no = %s", (row["job_no"],)).fetchone()
        if not owner or owner["customer"] != f"[PARTY_{link['party_id']}]":
            return "the shipment does not belong to the linked customer"
    others = {t for t in TOKEN_RE.findall(row["text"]) if t != f"[PARTY_{link['party_id']}]"}
    if others:
        return "the reply contains personal data or another party: " + ", ".join(sorted(others))
    return ""


def send_next(conn, telegram: Telegram, vault: Vault) -> bool:
    row = conn.execute(
        """select o.id, o.ticket_id, o.chat_token, o.text, t.party_id, t.job_no from outbox o join tickets t on t.id = o.ticket_id
           where o.status = 'queued' order by o.id limit 1 for update of o skip locked"""
    ).fetchone()
    if not row:
        conn.commit()
        return False
    conn.execute("update outbox set status = 'sending' where id = %s", (row["id"],))
    conn.commit()
    reason = why_blocked(conn, row)
    if reason:
        conn.execute("update outbox set status = 'blocked', error = %s where id = %s", (reason, row["id"]))
        conn.execute("update tickets set status = 'Manual reply needed', manual_reason = %s, updated_at = now() where id = %s", (f"sending stopped: {reason}", row["ticket_id"]))
        conn.execute("insert into ticket_changes (ticket_id, actor, action, reason) values (%s, 'sender', 'send stopped', %s)", (row["ticket_id"], reason))
        conn.commit()
        return True
    try:
        telegram.send(vault.value_of(row["chat_token"]), vault.reveal(row["text"]))
    except TelegramError as exc:
        conn.execute("update outbox set error = %s where id = %s", (f"{exc}; left as 'sending' for a supervisor to check, it is never resent by itself", row["id"]))
        conn.commit()
        return True
    conn.execute("update outbox set status = 'sent', sent_at = now() where id = %s", (row["id"],))
    conn.execute("update tickets set status = 'Sent', updated_at = now() where id = %s", (row["ticket_id"],))
    conn.execute("insert into ticket_messages (ticket_id, chat_token, direction, text) values (%s, %s, 'out', %s)", (row["ticket_id"], row["chat_token"], row["text"]))
    conn.execute("insert into ticket_changes (ticket_id, actor, action) values (%s, 'sender', 'sent')", (row["ticket_id"],))
    conn.commit()
    return True
