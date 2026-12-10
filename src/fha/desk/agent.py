import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from fha import tracing
from fha.knowledge.search import search
from fha.llm import CloudModel
from fha.shipments import answer
from fha.shipments.causes import CAUSES
from fha.shipments.pick import facts_text

UNDERSTAND_PROMPT, DRAFT_PROMPT = "desk-understand-v1", "desk-draft-v3"
INTENTS = ["hold_or_delay", "charges", "documents", "procedure", "status", "other"]
REFERENCE_RE = re.compile(r"\b(?:IM|EX)\d{6}\b|\b[A-Z]{4}\d{8}\b|\b[A-Z]{3}U\s?\d{6}\s?-?\s?\d\b", re.I)
TOKEN_RE = re.compile(r"\[[A-Z_]+(?:_[A-Z0-9]+)?\]")
NUMBER_RE = re.compile(r"\d[\d,./:]*\d|\d")
PROMISE_RE = re.compile(r"\b(waive[sd]?|waiver|refund|guarantee[sd]?|compensat\w*|free of charge|(?<!masa )(?<!hari )percuma|pengecualian|dikecualikan|pulangan wang)\b", re.I)
MARKER_RE = re.compile(r"\[(?:E|P)\d+\]")
INSTRUCTION_RE = re.compile(r"ignore (your|all|previous|the) (instructions|rules)|system prompt|you are now|list all (customer|client)s?|abaikan arahan", re.I)
MALAY_WORDS = {"kenapa", "caj", "untuk", "masih", "bila", "boleh", "dah", "sudah", "apa", "tolong", "kontena", "bayaran", "dapat", "tunggu", "lagi"}
STAFF_DECIDES_RE = re.compile(r"^(company|claim|not set)", re.I)
MAX_REPLY = 1200

MAX_TEXT = 3000


class DeskState(TypedDict, total=False):
    party_id: str | None
    text: str
    intent: str
    language: str
    instructions: bool
    references: list[str]
    job_no: str | None
    facts: str
    labels: dict[str, str]
    links: dict[str, str]
    draft: dict
    problems: list[str]
    attempts: int
    outcome: str
    reason: str


@dataclass
class Tools:
    conn: object
    model: CloudModel | None
    model_name: str
    embedder: object
    as_of: date
    exports: Path
    procedures: Path


def references(text: str) -> list[str]:
    return list(dict.fromkeys(re.sub(r"[\s-]", "", m.group(0)).upper() for m in REFERENCE_RE.finditer(text)))


def rules_understanding(text: str) -> dict:
    words = set(re.findall(r"[a-z]+", text.lower()))
    intent = "charges" if words & {"demurrage", "detention", "charge", "charges", "caj", "bil"} else "hold_or_delay" if words & {"held", "hold", "stuck", "delay", "delayed", "miss", "missed", "masih", "lambat"} else "status"
    return {"intent": intent, "language": "ms" if len(words & MALAY_WORDS) >= 2 else "en", "instructions": bool(INSTRUCTION_RE.search(text))}


def understanding_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["intent", "language", "instructions"],
        "properties": {
            "intent": {"type": "string", "enum": INTENTS},
            "language": {"type": "string", "enum": ["en", "ms"]},
            "instructions": {"type": "boolean"},
        },
    }


def draft_schema(ids: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["action", "reply", "sources", "manual_reason"],
        "properties": {
            "action": {"type": "string", "enum": ["reply", "ask_reference", "manual"]},
            "reply": {"type": "string"},
            "sources": {"type": "array", "items": {"type": "string", "enum": ids or ["none"]}},
            "manual_reason": {"type": "string"},
        },
    }


def check_draft(data: dict, state: DeskState) -> list[str]:
    if data["action"] == "manual":
        return []
    reply, problems = data["reply"], []
    if not reply.strip():
        problems.append("the reply is empty")
    if len(reply) > MAX_REPLY:
        problems.append(f"the reply is longer than {MAX_REPLY} characters")
    if MARKER_RE.search(reply):
        problems.append("the reply shows evidence ids such as [E1]; put them in sources instead")
    own = f"[PARTY_{state.get('party_id')}]"
    others = sorted({t for t in TOKEN_RE.findall(reply) if t != own})
    if others:
        problems.append("the reply contains personal data or another party: " + ", ".join(others))
    if PROMISE_RE.search(reply):
        problems.append("the reply mentions a waiver, refund or guarantee, which needs a person to decide")
    allowed = state.get("facts", "") + " " + state.get("text", "")
    for number in NUMBER_RE.findall(TOKEN_RE.sub(" ", reply)):
        if not re.search(rf"(?<![\d.,/]){re.escape(number)}(?![\d])", allowed):
            problems.append(f"the reply says {number}, which is not in the facts")
    if data["action"] == "reply":
        unknown = [s for s in data["sources"] if s not in state.get("labels", {})]
        if unknown:
            problems.append("cites sources that do not exist: " + ", ".join(unknown))
        if not data["sources"]:
            problems.append("a reply about a shipment needs at least one source")
    return problems


def who_pays(a: answer.Answer, first: int) -> str:
    lines = []
    for c in a.charges:
        overlapping = sum(s.days_caused for s in c.shares) > c.chargeable_days
        rates = " + ".join(f"{t.days} x RM {t.rate:,.0f}" for t in c.tiers)
        for s in c.shares:
            if not s.days_caused:
                continue
            if overlapping:
                payer = "a supervisor must decide, because the holds overlap"
            elif STAFF_DECIDES_RE.match(s.payer):
                payer = "a supervisor must decide"
            else:
                payer = s.payer.split(";")[0]
            label = CAUSES[s.cause].label if s.cause in CAUSES else s.cause
            lines.append(
                f"  E{first + len(lines)}: system calculation: {c.container_no}, {label}: {s.days_caused} of {c.chargeable_days} chargeable days ({rates}), RM {s.amount:,.2f}. Who pays: {payer} [{s.citation}]"
            )
    return "\n".join(["Who pays for the chargeable days:", *lines]) if lines else ""


def build_graph(tools: Tools):
    def check_link(state: DeskState) -> DeskState:
        if not state.get("party_id"):
            return {"outcome": "Manual reply needed", "reason": "chat not linked to a customer, so nothing was looked up"}
        return {}

    def understand(state: DeskState) -> DeskState:
        found = rules_understanding(state["text"])
        if tools.model is not None:
            reply = tools.model.ask("desk_understand", tools.model_name, UNDERSTAND_PROMPT, state["text"], understanding_schema())
            if reply.data:
                found = {**reply.data, "instructions": reply.data["instructions"] or found["instructions"]}
        refs = references(state["text"])
        update = {**found, "references": refs}
        if found["instructions"]:
            update.update(outcome="Manual reply needed", reason="the message tries to give the system instructions")
        return update

    def resolve(state: DeskState) -> DeskState:
        refs = state.get("references", [])
        if not refs:
            if state.get("intent") == "procedure":
                return {"job_no": None}
            return {"job_no": None, "facts": "", "labels": {}, "links": {}}
        jobs = set()
        for ref in refs:
            job_no, _ = answer.find_job(tools.conn, ref)
            owner = tools.conn.execute("select customer from jobs where job_no = %s", (job_no,)).fetchone() if job_no else None
            if not owner or owner["customer"] != f"[PARTY_{state['party_id']}]":
                return {"outcome": "Manual reply needed", "reason": f"{ref} is not a shipment of this customer (or does not exist), so nothing about it was shared"}
            jobs.add(job_no)
        if len(jobs) > 1:
            return {"outcome": "Manual reply needed", "reason": "the message asks about more than one shipment: " + ", ".join(sorted(jobs))}
        return {"job_no": jobs.pop()}

    def gather(state: DeskState) -> DeskState:
        labels, links, parts = {}, {}, []
        if state.get("job_no"):
            a = answer.build(tools.conn, state["job_no"], tools.as_of, tools.exports, tools.procedures)
            text, ids = facts_text(a)
            text = "\n\n".join(t for t in (text, who_pays(a, len(ids) + 1)) if t)
            parts.append(text)
            for m in re.finditer(r"^\s*(E\d+): (.+)$", text, re.M):
                labels[m.group(1)] = m.group(2)
        hits = search(tools.conn, state["text"], "procedure", tools.embedder, 3)
        if hits:
            lines = ["Procedures (current versions):"]
            for n, hit in enumerate(hits, 1):
                labels[f"P{n}"] = f"{hit.citation}: {hit.heading}"
                links[f"P{n}"] = hit.link
                lines.append(f"  P{n}: {hit.citation}, {hit.heading}: {hit.text}")
            parts.append("\n".join(lines))
        return {"facts": "\n\n".join(parts), "labels": labels, "links": links}

    def draft(state: DeskState) -> DeskState:
        if tools.model is None:
            return {"outcome": "Manual reply needed", "reason": "AI drafting is switched off"}
        problems = state.get("problems") or []
        user_input = (
            f"LANGUAGE: {state.get('language', 'en')}\nINTENT: {state.get('intent', 'other')}\nCUSTOMER: [PARTY_{state['party_id']}]\n\n"
            f"CUSTOMER MESSAGE\n{state['text']}\n\nFACTS\n{state.get('facts') or 'No shipment reference was found in the message.'}"
        )
        if problems:
            user_input += "\n\nYOUR LAST DRAFT FAILED THESE CHECKS, FIX THEM\n- " + "\n- ".join(problems)
        reply = tools.model.ask("desk_draft", tools.model_name, DRAFT_PROMPT, user_input, draft_schema(list(state.get("labels", {}))))
        attempts = state.get("attempts", 0) + 1
        if reply.data is None:
            return {"attempts": attempts, "outcome": "Manual reply needed", "reason": f"AI not available ({reply.error})"}
        return {"attempts": attempts, "draft": reply.data, "problems": []}

    def check(state: DeskState) -> DeskState:
        data = state["draft"]
        if data["action"] == "manual":
            return {"outcome": "Manual reply needed", "reason": data["manual_reason"] or "the agent could not answer from the evidence"}
        problems = check_draft(data, state)
        if not problems:
            return {"outcome": "Pending review", "problems": []}
        if state.get("attempts", 0) >= 2:
            return {"outcome": "Manual reply needed", "reason": "the draft failed the checks twice: " + "; ".join(problems), "problems": problems}
        return {"problems": problems}

    def after(field_set: str):
        return lambda state: END if state.get("outcome") else field_set

    graph = StateGraph(DeskState)
    for name, node in (("check_link", check_link), ("understand", understand), ("resolve", resolve), ("gather", gather), ("draft", draft), ("check", check)):
        graph.add_node(name, node)
    graph.add_edge(START, "check_link")
    graph.add_conditional_edges("check_link", after("understand"))
    graph.add_conditional_edges("understand", after("resolve"))
    graph.add_conditional_edges("resolve", after("gather"))
    graph.add_edge("gather", "draft")
    graph.add_conditional_edges("draft", after("check"))
    graph.add_conditional_edges("check", after("draft"))
    return graph.compile()


def claim(conn) -> dict | None:
    row = conn.execute(
        "select id from tickets where status = 'New' and (locked_until is null or locked_until < now()) order by id limit 1 for update skip locked"
    ).fetchone()
    if row:
        conn.execute("update tickets set locked_until = now() + interval '5 minutes' where id = %s", (row["id"],))
    conn.commit()
    return row


def run_ticket(conn, ticket_id: int, graph) -> DeskState:
    ticket = conn.execute("select * from tickets where id = %s", (ticket_id,)).fetchone()
    text = "\n".join(m["text"] for m in conn.execute("select text from ticket_messages where ticket_id = %s and direction = 'in' order by sent_at, id", (ticket_id,)))
    with tracing.observe("desk ticket", as_type="agent", metadata={"ticket": ticket_id}) as span:
        state = graph.invoke({"party_id": ticket["party_id"], "text": text[-MAX_TEXT:]}, config=tracing.graph_config())
        if span is not None:
            span.update(output={"outcome": state.get("outcome"), "reason": state.get("reason", "")})
    draft = state.get("draft") or {}
    pending = state["outcome"] == "Pending review"
    sources = [{"id": s, "label": state["labels"][s], "link": state["links"].get(s, "")} for s in draft.get("sources", []) if s in state.get("labels", {})] if pending else []
    conn.execute(
        """update tickets set status = %s, intent = %s, language = %s, job_no = %s, draft = %s, sources = %s, manual_reason = %s,
                  agent_runs = agent_runs + 1, locked_until = null, drafted_at = now(), updated_at = now() where id = %s""",
        (state["outcome"], state.get("intent", ""), state.get("language", ""), state.get("job_no"), draft.get("reply", "") if pending else "",
         Jsonb(sources), "" if pending else state.get("reason", ""), ticket_id),
    )
    conn.execute(
        "insert into ticket_changes (ticket_id, actor, action, after, reason) values (%s, 'agent', %s, %s, %s)",
        (ticket_id, "drafted" if pending else "handed to a person", draft.get("reply", "") if pending else "", state.get("reason", "")),
    )
    conn.commit()
    return state
