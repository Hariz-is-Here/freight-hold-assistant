import re
from dataclasses import dataclass, field
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from fha import tracing
from fha.desk.access import visible_sql
from fha.knowledge.search import PERSONAL_TOKEN, Hit, search
from fha.llm import CloudModel

ROUTE_PROMPT, ANSWER_PROMPT = "chat-route-v1", "chat-answer-v1"
STATUSES = ["New", "Pending review", "Manual reply needed", "Approved", "Sent", "Rejected", "Closed"]
TICKET_WORDS = re.compile(r"\b(tickets?|overdue|pending|waiting|assigned|queue|draft|drafts|approv\w*|reject\w*|manual)\b", re.I)
ID_RE = re.compile(r"\[([PCT]\d+)\]")
MAX_TICKETS = 30


@dataclass
class ChatAnswer:
    text: str
    sources: list[dict] = field(default_factory=list)
    how: str = "AI"


class ChatState(TypedDict, total=False):
    question: str
    route: dict
    hits: list[Hit]
    tickets: list[dict]
    note: str
    answer: ChatAnswer


def route_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["use_knowledge", "knowledge_query", "use_tickets", "status", "overdue_only", "mine_only", "job_no"],
        "properties": {
            "use_knowledge": {"type": "boolean"},
            "knowledge_query": {"type": "string"},
            "use_tickets": {"type": "boolean"},
            "status": {"type": "array", "items": {"type": "string", "enum": STATUSES}},
            "overdue_only": {"type": "boolean"},
            "mine_only": {"type": "boolean"},
            "job_no": {"type": "string"},
        },
    }


def answer_schema(ids: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "sources"],
        "properties": {"answer": {"type": "string"}, "sources": {"type": "array", "items": {"type": "string", "enum": ids or ["none"]}}},
    }


def rules_route(question: str) -> dict:
    tickets = bool(TICKET_WORDS.search(question))
    job = re.search(r"\b(?:IM|EX)\d{6}\b", question.upper())
    return {
        "use_knowledge": not tickets, "knowledge_query": question, "use_tickets": tickets, "status": [],
        "overdue_only": "overdue" in question.lower(), "mine_only": bool(re.search(r"\b(my|mine)\b", question.lower())), "job_no": job.group(0) if job else "",
    }


def ticket_rows(conn, user: dict, route: dict, reminder_minutes: int) -> list[dict]:
    where, params = visible_sql(user)
    conditions, values = [where], list(params)
    if route.get("status"):
        conditions.append("t.status = any(%s)")
        values.append(route["status"])
    if route.get("overdue_only"):
        conditions.append("t.status = 'Pending review' and t.drafted_at < now() - make_interval(mins => %s)")
        values.append(reminder_minutes)
    if route.get("mine_only"):
        conditions.append("t.assigned_to = %s")
        values.append(user["id"])
    if route.get("job_no"):
        conditions.append("t.job_no = %s")
        values.append(route["job_no"].strip().upper())
    return conn.execute(
        f"""select t.id, t.status, t.job_no, t.intent, t.manual_reason, s.username as assignee,
                   round(extract(epoch from now() - coalesce(t.drafted_at, t.created_at)) / 60) as minutes,
                   (t.status = 'Pending review' and t.drafted_at < now() - make_interval(mins => %s)) as overdue
            from tickets t left join staff s on s.id = t.assigned_to
            where {' and '.join(conditions)} order by t.updated_at desc limit {MAX_TICKETS}""",
        (reminder_minutes, *values),
    ).fetchall()


def ticket_line(row: dict) -> str:
    hours, minutes = divmod(int(row["minutes"] or 0), 60)
    parts = [f"T{row['id']}: {row['status']}", f"job {row['job_no'] or 'none'}", f"intent {row['intent'] or 'not read'}",
             f"assigned to {row['assignee'] or 'nobody'}", f"{hours}h {minutes}m since {'drafted' if row['status'] == 'Pending review' else 'opened'}"]
    if row["overdue"]:
        parts.append("OVERDUE for review")
    if row["manual_reason"]:
        parts.append(f"reason: {row['manual_reason']}")
    return ", ".join(parts)


def tool_text(state: ChatState) -> tuple[str, dict[str, dict]]:
    lines, sources = [], {}
    procedures = [h for h in state.get("hits", []) if h.source == "procedure"]
    cases = [h for h in state.get("hits", []) if h.source == "case"]
    for prefix, hits, label in (("P", procedures, "PROCEDURES (current rules)"), ("C", cases, "CLOSED CASES (history, not rules)")):
        if hits:
            lines.append(label)
        for n, hit in enumerate(hits, 1):
            sources[f"{prefix}{n}"] = {"label": f"{hit.citation}: {hit.heading}", "link": hit.link}
            lines.append(f"[{prefix}{n}] {hit.title}, {hit.citation}. {hit.heading}: {hit.text}")
    if state.get("tickets") is not None:
        lines.append("TICKETS (only those this staff member may see)")
        for row in state["tickets"]:
            sources[f"T{row['id']}"] = {"label": f"ticket {row['id']} ({row['status']})", "link": f"/tickets/{row['id']}"}
            lines.append(f"[T{row['id']}] " + ticket_line(row))
        if not state["tickets"]:
            lines.append("No tickets match.")
    if state.get("note"):
        lines.append(state["note"])
    return "\n".join(lines), sources


def check(data: dict, sources: dict) -> list[str]:
    problems = []
    cited = set(ID_RE.findall(data["answer"])) | set(data["sources"])
    unknown = sorted(i for i in cited if i not in sources)
    if unknown:
        problems.append("cites sources that do not exist: " + ", ".join(unknown))
    if PERSONAL_TOKEN.search(data["answer"]):
        problems.append("passes on personal details")
    if not data["answer"].strip():
        problems.append("empty answer")
    return problems


def build_graph(conn, user: dict, model: CloudModel | None, model_name: str, embedder, reminder_minutes: int):
    def route(state: ChatState) -> ChatState:
        found = rules_route(state["question"])
        if model is not None:
            reply = model.ask("chat_route", model_name, ROUTE_PROMPT, f"ROLE: {user['role']}\nQUESTION: {state['question']}", route_schema())
            if reply.data:
                found = reply.data
        return {"route": found}

    def tools(state: ChatState) -> ChatState:
        r, update = state["route"], {"hits": []}
        if r["use_knowledge"]:
            query = r["knowledge_query"] or state["question"]
            update["hits"] = search(conn, query, "procedure", embedder, 4) + search(conn, query, "case", embedder, 2)
        if r["use_tickets"]:
            if user["role"] == "admin":
                update["note"] = "This staff member is an admin, and admins don't see tickets."
                update["tickets"] = []
            else:
                update["tickets"] = ticket_rows(conn, user, r, reminder_minutes)
        return update

    def answer(state: ChatState) -> ChatState:
        text, sources = tool_text(state)
        if not text.strip() or (not state.get("hits") and state.get("tickets") is None):
            return {"answer": ChatAnswer("No matching procedure, case or ticket. I can answer questions about procedures, past cases and the tickets you can see.", [], "search only")}
        fallback = ChatAnswer("These are the results I found. Read them before acting.", [{"id": k, **v} for k, v in sources.items()], "search only")
        if model is None:
            return {"answer": fallback}
        reply = model.ask("chat_answer", model_name, ANSWER_PROMPT, f"QUESTION\n{state['question']}\n\nTOOL RESULTS\n{text}", answer_schema(list(sources)))
        if reply.data is None:
            fallback.text = f"AI not used ({reply.error}). " + fallback.text
            return {"answer": fallback}
        problems = check(reply.data, sources)
        if problems:
            fallback.text = "AI answer failed the checks (" + "; ".join(problems) + "). " + fallback.text
            return {"answer": fallback}
        cited = sorted(set(ID_RE.findall(reply.data["answer"])) | set(reply.data["sources"]), key=lambda i: ("PCT".index(i[0]), int(i[1:])))
        body = ID_RE.sub(lambda m: f"[{sources[m.group(1)]['label'].split(':')[0]}]", reply.data["answer"])
        return {"answer": ChatAnswer(body, [{"id": i, **sources[i]} for i in cited])}

    graph = StateGraph(ChatState)
    graph.add_node("route", route)
    graph.add_node("tools", tools)
    graph.add_node("answer", answer)
    graph.add_edge(START, "route")
    graph.add_edge("route", "tools")
    graph.add_edge("tools", "answer")
    graph.add_edge("answer", END)
    return graph.compile()


def ask(conn, user: dict, question: str, model, model_name: str, embedder, reminder_minutes: int) -> ChatAnswer:
    with tracing.observe("assistant question", as_type="agent", metadata={"role": user["role"]}):
        return build_graph(conn, user, model, model_name, embedder, reminder_minutes).invoke({"question": question}, config=tracing.graph_config())["answer"]
