import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

from fha.llm import CloudModel
from fha.readers.common import parse_date
from fha.shipments.causes import CAUSES, MILESTONES, PARTIES

PROMPT = "events-v2"
TASK = "events"
MAX_QUOTE_WORDS = 40
SENDER_WORDS = {
    "internal": "the forwarder's own staff",
    "customer": "a customer",
    "carrier": "a shipping line or its agent",
    "terminal": "a port terminal",
    "depot": "a container depot",
    "overseas party": "an overseas shipper or buyer",
    "other": "someone outside the company",
    "unknown": "an unknown sender",
}

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["events"],
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["cause", "stage", "milestone", "party", "date_text", "quote", "summary"],
                "properties": {
                    "cause": {"type": "string", "enum": [*CAUSES, "none"]},
                    "stage": {"type": "string", "enum": ["raised", "resolved", "mentioned", "none"]},
                    "milestone": {"type": "string", "enum": list(MILESTONES)},
                    "party": {"type": "string", "enum": list(PARTIES)},
                    "date_text": {"type": "string"},
                    "quote": {"type": "string"},
                    "summary": {"type": "string"},
                },
            },
        }
    },
}


@dataclass
class Message:
    id: int
    kind: str
    source: str
    sent: object
    sender_kind: str
    subject: str
    body: str


def message_input(m: Message) -> str:
    if m.kind == "email":
        when = m.sent.strftime("%d/%m/%Y %H:%M") if m.sent else "unknown date"
        head = f"Email sent {when} by {SENDER_WORDS.get(m.sender_kind, 'an unknown sender')}.\nSubject: {m.subject}\n"
    else:
        head = "Operations tracker remark written by staff, no date recorded.\n"
    return head + 'Message:\n"""\n' + m.body + '\n"""'


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def quote_found(quote: str, m: Message) -> bool:
    q = _squash(quote)
    if len(q) < 3 or len(q.split()) > MAX_QUOTE_WORDS:
        return False
    return q in _squash(m.body) or q in _squash(m.subject)


def mentioned_date(date_text: str, m: Message) -> date | None:
    if not date_text or not date_text.strip():
        return None
    if _squash(date_text) not in _squash(m.subject + " " + m.body):
        return None
    year = m.sent.year if m.sent else None
    return parse_date(date_text.strip(), year)


def check_events(raw: list[dict], m: Message) -> tuple[list[dict], Counter]:
    kept, dropped = [], Counter()
    for e in raw:
        if not quote_found(e.get("quote", ""), m):
            dropped["quote not in the message"] += 1
            continue
        if e["cause"] == "none" and e["milestone"] == "none":
            dropped["no cause and no milestone"] += 1
            continue
        if e["cause"] == "none":
            e["stage"] = "none"
        e["mentioned_date"] = mentioned_date(e.get("date_text", ""), m)
        if e.get("date_text") and e["mentioned_date"] is None:
            dropped["date not in the message (date kept out)"] += 1
        kept.append(e)
    return kept, dropped


def extract(conn, model: CloudModel, model_name: str, limit: int | None = None) -> Counter:
    counts = Counter()
    rows = conn.execute(
        "select m.id, m.kind, m.source, m.sent, m.sender_kind, m.subject, m.body, array_agg(l.job_no) jobs, array_agg(j.direction) directions"
        " from messages m join message_links l on l.message_id = m.id join jobs j on j.job_no = l.job_no"
        " group by m.id order by m.id"
    ).fetchall()
    if limit:
        rows = rows[:limit]
    conn.execute("delete from events where made_by = 'model'")

    def work(row):
        m = Message(row["id"], row["kind"], row["source"], row["sent"], row["sender_kind"], row["subject"], row["body"])
        return row, m, model.ask(TASK, model_name, PROMPT, message_input(m), SCHEMA)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for row, m, reply in pool.map(work, rows):
            counts["messages"] += 1
            if reply.data is None:
                counts[f"failed: {reply.error[:60]}"] += 1
                continue
            counts["from cache" if reply.cached else "asked the model"] += 1
            kept, dropped = check_events(reply.data.get("events", []), m)
            counts.update({f"dropped: {k}": v for k, v in dropped.items()})
            for job_no, direction in zip(row["jobs"], row["directions"]):
                for e in kept:
                    if e["cause"] != "none" and CAUSES[e["cause"]].direction != direction:
                        counts["dropped: cause for the other direction"] += 1
                        continue
                    conn.execute(
                        "insert into events (job_no, on_date, mentioned_date, kind, cause, stage, party, summary, quote, source, message_id, made_by, model, prompt_version)"
                        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'model', %s, %s)",
                        (
                            job_no,
                            m.sent.date() if m.sent else None,
                            e["mentioned_date"],
                            e["milestone"] if e["milestone"] != "none" else "cause",
                            "" if e["cause"] == "none" else e["cause"],
                            e["stage"],
                            e["party"],
                            e["summary"],
                            e["quote"],
                            m.source,
                            m.id,
                            reply.model,
                            PROMPT,
                        ),
                    )
                    counts["events kept"] += 1
            if counts["messages"] % 25 == 0:
                conn.commit()
    conn.commit()
    return counts
