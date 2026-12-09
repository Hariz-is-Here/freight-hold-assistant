import csv
from datetime import datetime, timezone
from pathlib import Path

from fha.desk.telegram import Telegram
from fha.privacy.mask import Masker
from fha.privacy.vault import Vault

JOIN_MINUTES = 10
MAX_AGENT_RUNS = 3
BUSY_REASON = "the customer kept writing and the agent already drafted 3 times on this ticket, so a person should read the messages"
OPEN = ("New", "Pending review", "Manual reply needed")


def offset(conn) -> int:
    row = conn.execute("select value from desk_state where key = 'telegram_offset'").fetchone()
    return int(row["value"]) if row else 0


def poll(conn, telegram: Telegram, vault: Vault, masker: Masker) -> int:
    saved = 0
    for update in telegram.updates(offset(conn)):
        message = update.get("message") or {}
        chat = (message.get("chat") or {}).get("id")
        text = message.get("text") or ""
        if chat is not None and text.strip():
            token = vault.add("CHAT", str(chat), "telegram update")
            sent = datetime.fromtimestamp(message.get("date", 0) or datetime.now().timestamp(), timezone.utc)
            masked = masker.mask(text[:2000], "telegram message").text
            inserted = conn.execute(
                "insert into ticket_messages (update_id, chat_token, direction, text, sent_at) values (%s, %s, 'in', %s, %s) on conflict (update_id) do nothing",
                (update["update_id"], token, masked, sent),
            ).rowcount
            saved += inserted
        conn.execute(
            "insert into desk_state (key, value) values ('telegram_offset', %s) on conflict (key) do update set value = excluded.value",
            (str(update["update_id"] + 1),),
        )
        conn.commit()
    return saved


def least_busy_ops(conn) -> int | None:
    row = conn.execute(
        """select s.id from staff s left join tickets t on t.assigned_to = s.id and t.status in ('New', 'Pending review', 'Manual reply needed')
           where s.role = 'ops' and s.active group by s.id order by count(t.id), s.id limit 1"""
    ).fetchone()
    return row["id"] if row else None


def file_messages(conn) -> int:
    filed = 0
    for m in conn.execute("select id, chat_token from ticket_messages where ticket_id is null and direction = 'in' order by id").fetchall():
        link = conn.execute("select party_id from chat_links where chat_token = %s and active", (m["chat_token"],)).fetchone()
        party = link["party_id"] if link else None
        open_ticket = conn.execute(
            f"select id from tickets where chat_token = %s and status in {OPEN} and updated_at > now() - interval '{JOIN_MINUTES} minutes' order by id desc limit 1",
            (m["chat_token"],),
        ).fetchone()
        if open_ticket:
            ticket_id = open_ticket["id"]
            conn.execute(
                """update tickets set party_id = %s, updated_at = now(), locked_until = null,
                          status = case when agent_runs >= %s then 'Manual reply needed' else 'New' end,
                          manual_reason = case when agent_runs >= %s then %s else manual_reason end,
                          draft = case when agent_runs >= %s then '' else draft end
                   where id = %s""",
                (party, MAX_AGENT_RUNS, MAX_AGENT_RUNS, BUSY_REASON, MAX_AGENT_RUNS, ticket_id),
            )
        else:
            ticket_id = conn.execute(
                "insert into tickets (chat_token, party_id, assigned_to) values (%s, %s, %s) returning id",
                (m["chat_token"], party, least_busy_ops(conn)),
            ).fetchone()["id"]
        conn.execute("update ticket_messages set ticket_id = %s where id = %s", (ticket_id, m["id"]))
        conn.commit()
        filed += 1
    return filed


def import_contacts(conn, path: Path, vault: Vault, actor: str) -> int:
    linked = 0
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            chat, party = (row.get("chat_id") or "").strip(), (row.get("party_id") or "").strip()
            if not chat or not party:
                continue
            token = vault.add("CHAT", chat, f"telegram_contacts {party}", party)
            linked += conn.execute(
                "insert into chat_links (chat_token, party_id, linked_by) values (%s, %s, %s) on conflict (chat_token) do nothing",
                (token, party, actor),
            ).rowcount
    return linked


def link(conn, vault: Vault, chat_id: str, party_id: str, actor: str) -> str:
    token = vault.add("CHAT", chat_id.strip(), f"linked by {actor}", party_id)
    conn.execute(
        "insert into chat_links (chat_token, party_id, linked_by) values (%s, %s, %s) on conflict (chat_token) do update set party_id = excluded.party_id, linked_by = excluded.linked_by, linked_at = now(), active = true",
        (token, party_id.strip(), actor),
    )
    return token
