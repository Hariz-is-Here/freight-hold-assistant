import logging
import time

from fha import db
from fha.desk import agent, inbox, outbox, reminders
from fha.desk.telegram import Telegram, TelegramError
from fha.llm import RUN_LOG
from fha.privacy import retention
from fha.privacy.mask import Masker
from fha.privacy.vault import PostgresVault

log = logging.getLogger("fha.worker")
POLL_SECONDS = 3
REMINDER_SECONDS = 60
PURGE_SECONDS = 24 * 3600
AGENT_BATCH = 5


def one_round(config, conn, tools_for, telegram: Telegram, masker: Masker, vault, check_reminders: bool) -> dict:
    done = {"saved": 0, "filed": 0, "drafted": 0, "sent": 0, "reminded": 0}
    try:
        done["saved"] = inbox.poll(conn, telegram, vault, masker)
    except TelegramError as exc:
        conn.rollback()
        log.warning("telegram poll: %s", exc)
    done["filed"] = inbox.file_messages(conn)
    graph = None
    for _ in range(AGENT_BATCH):
        row = agent.claim(conn)
        if not row:
            break
        graph = graph or agent.build_graph(tools_for(conn))
        agent.run_ticket(conn, row["id"], graph)
        done["drafted"] += 1
    while outbox.send_next(conn, telegram, vault):
        done["sent"] += 1
    if check_reminders:
        try:
            done["reminded"] = reminders.send_due(conn, config.review_reminder_minutes, config.smtp_host, config.smtp_port, config.smtp_from, config.app_base_url, config.company_email_domain)
        except OSError as exc:
            conn.rollback()
            log.warning("reminder email: %s", exc)
    return done


def run(config, tools_for, masker_for, once: bool = False) -> None:
    telegram = Telegram(config.telegram_api_base, config.telegram_bot_token)
    last_reminder = last_purge = 0.0
    while True:
        with db.connect(config) as conn:
            vault = PostgresVault(config.vault_key, conn)
            due = time.monotonic() - last_reminder >= REMINDER_SECONDS
            done = one_round(config, conn, tools_for, telegram, masker_for(vault), vault, due)
            if due:
                last_reminder = time.monotonic()
            if time.monotonic() - last_purge >= PURGE_SECONDS or not last_purge:
                removed = retention.purge(conn, config.retention_days, config.log_retention_days, RUN_LOG)
                done["purged"] = sum(removed.values())
                last_purge = time.monotonic()
        if any(done.values()):
            log.info("worker: %s", ", ".join(f"{k} {v}" for k, v in done.items() if v))
        if once:
            return
        time.sleep(POLL_SECONDS)
