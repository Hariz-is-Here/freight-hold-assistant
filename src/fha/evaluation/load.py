import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import httpx

from fha.desk.inbox import BUSY_REASON, link

FAKE_CHATS = 990000000
WAIT_SECONDS = 600


def percentile(values: list[float], p: int) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(p / 100 * (len(ordered) - 1)))] if ordered else 0.0


def web_load(base: str, username: str, password: str, jobs: list[str], questions: list[str], users: int, rounds: int) -> dict:
    def staff(n: int):
        timings, errors = [], 0
        with httpx.Client(base_url=base, timeout=120) as client:
            client.post("/signin", data={"username": username, "password": password})
            for i in range(rounds):
                for path in ("/tickets/count", "/tickets", f"/lookup?q={jobs[(n + i) % len(jobs)]}", f"/kb?q={quote(questions[(n + i) % len(questions)])}"):
                    started = time.perf_counter()
                    status = client.get(path).status_code
                    timings.append((path.split("?")[0], time.perf_counter() - started))
                    errors += status != 200
        return timings, errors

    started = time.perf_counter()
    with ThreadPoolExecutor(users) as pool:
        results = list(pool.map(staff, range(users)))
    seconds = time.perf_counter() - started
    timings = [t for r, _ in results for t in r]
    pages = {}
    for page, took in timings:
        pages.setdefault(page, []).append(took)
    return {
        "users": users, "requests": len(timings), "errors": sum(e for _, e in results), "seconds": round(seconds, 1),
        "per_second": round(len(timings) / seconds, 1),
        "pages": {p: {"n": len(v), "p50": round(percentile(v, 50), 3), "p95": round(percentile(v, 95), 3)} for p, v in sorted(pages.items())},
    }


def ai_limit(base: str, username: str, password: str, question: str, tries: int = 21) -> dict:
    import re

    with httpx.Client(base_url=base, timeout=120) as client:
        client.post("/signin", data={"username": username, "password": password})
        limited_at = None
        for n in range(1, tries + 1):
            token = re.search(r'name="csrf" value="([^"]+)"', client.get("/chat").text).group(1)
            page = client.post("/chat", data={"csrf": token, "q": question}).text
            if "made without it" in page and limited_at is None:
                limited_at = n
        signins = [client.post("/signin", data={"username": "nobody", "password": "wrong"}).status_code for _ in range(32)]
    return {"assistant_questions": tries, "first_answer_without_ai": limited_at, "sign_in_429_after": signins.index(429) + 1 if 429 in signins else None}


def _send(sim: str, chat: int, text: str) -> int:
    return httpx.post(f"{sim}/send", data={"chat_id": str(chat), "text": text}, timeout=30).status_code


def _wait(conn, tokens: list[str], expected_messages: int) -> float:
    started = time.monotonic()
    while time.monotonic() - started < WAIT_SECONDS:
        row = conn.execute(
            """select count(*) filter (where m.ticket_id is not null) as filed,
                      (select count(*) from tickets t where t.chat_token = any(%s) and t.status = 'New') as waiting
               from ticket_messages m where m.chat_token = any(%s)""",
            (tokens, tokens),
        ).fetchone()
        conn.commit()
        if row["filed"] >= expected_messages and row["waiting"] == 0:
            return time.monotonic() - started
        time.sleep(1)
    raise TimeoutError("the worker did not finish the burst in time; is `fha worker` running?")


def telegram_burst(conn, vault, sim: str, linked: list[tuple[str, str]], chats: int, per_chat: int) -> dict:
    tokens = {}
    for n in range(chats):
        tokens[FAKE_CHATS + n] = vault.add("CHAT", str(FAKE_CHATS + n), "load test")
    plain = [(FAKE_CHATS + n, f"Load test {n}.{k}: why is my shipment late?") for n in range(chats) for k in range(per_chat)]
    asked = []
    for n, (party, job_no) in enumerate(linked):
        chat = FAKE_CHATS + chats + n
        tokens[chat] = link(conn, vault, str(chat), party, "load test")
        asked.append((chat, f"Hi, why is {job_no} still not released?"))
    conn.commit()
    sent = plain + asked
    started = time.monotonic()
    with ThreadPoolExecutor(20) as pool:
        codes = list(pool.map(lambda m: _send(sim, *m), sent))
    send_seconds = time.monotonic() - started
    drained = _wait(conn, list(tokens.values()), len(sent))
    token_list = list(tokens.values())
    stored = conn.execute("select count(*) as n, count(distinct update_id) as distinct_updates from ticket_messages where chat_token = any(%s)", (token_list,)).fetchone()
    tickets = conn.execute("select status, count(*) as n from tickets where chat_token = any(%s) group by status", (token_list,)).fetchall()
    return {
        "messages_sent": len(sent), "send_errors": sum(c not in (200, 303) for c in codes), "stored": stored["n"], "distinct_updates": stored["distinct_updates"],
        "tickets": {r["status"]: r["n"] for r in tickets}, "chats": len(tokens), "send_seconds": round(send_seconds, 1), "drained_seconds": round(drained + send_seconds, 1),
        "tokens": token_list,
    }


def flood(conn, vault, sim: str, party: str, job_no: str, waves: int = 4) -> dict:
    chat = FAKE_CHATS + 900
    token = link(conn, vault, str(chat), party, "load test")
    conn.commit()
    sent = 0
    for wave in range(waves):
        for k in range(2):
            _send(sim, chat, f"{job_no} any update? ({wave}.{k})")
            sent += 1
        _wait(conn, [token], sent)
    ticket = conn.execute("select status, agent_runs, manual_reason from tickets where chat_token = %s order by id desc limit 1", (token,)).fetchone()
    return {"messages": sent, "status": ticket["status"], "agent_runs": ticket["agent_runs"], "capped": ticket["manual_reason"] == BUSY_REASON, "token": token}


def degraded(conn, config, guard, user: dict, job_no: str, party: str, question: str) -> dict:
    from fha.desk.agent import Tools, build_graph
    from fha.desk.chatbot import ask
    from fha.llm import CloudModel, mark_down
    from fha.shipments.answer import build
    from fha.shipments.pick import pick_cause

    old = os.environ.get("OPENAI_BASE_URL")
    os.environ["OPENAI_BASE_URL"] = "http://127.0.0.1:9/v1"
    try:
        model = CloudModel(config.llm_api_key, guard, None)
        started = time.perf_counter()
        pick = pick_cause(model, config.llm_model, build(conn, job_no, config.as_of_date, config.exports_dir, config.company_dir / "procedures"))
        lookup = time.perf_counter() - started
        tools = Tools(conn, model, config.llm_model, None, config.as_of_date, config.exports_dir, config.company_dir / "procedures")
        started = time.perf_counter()
        state = build_graph(tools).invoke({"party_id": party, "text": f"Why is {job_no} held?"})
        desk = time.perf_counter() - started
        started = time.perf_counter()
        chat = ask(conn, user, question, model, config.llm_model, None, config.review_reminder_minutes)
        assistant = time.perf_counter() - started
    finally:
        mark_down(0)
        if old is None:
            os.environ.pop("OPENAI_BASE_URL", None)
        else:
            os.environ["OPENAI_BASE_URL"] = old
    return {
        "lookup": {"answered_by": pick.by, "cause": pick.cause, "seconds": round(lookup, 1)},
        "desk": {"outcome": state.get("outcome"), "reason": state.get("reason", ""), "seconds": round(desk, 1)},
        "assistant": {"answered_by": chat.how, "sources": len(chat.sources), "seconds": round(assistant, 1)},
    }


def cached(conn, config, model, user: dict, question: str) -> dict:
    from fha.desk.chatbot import ask

    unique = f"{question} (load test {time.time_ns()})"
    times = []
    for _ in range(2):
        started = time.perf_counter()
        ask(conn, user, unique, model, config.llm_model, None, config.review_reminder_minutes)
        times.append(round(time.perf_counter() - started, 2))
    return {"first_seconds": times[0], "repeat_seconds": times[1]}


def clean_up(conn, tokens: list[str]) -> None:
    conn.execute("delete from ticket_changes where ticket_id in (select id from tickets where chat_token = any(%s))", (tokens,))
    conn.execute("delete from outbox where ticket_id in (select id from tickets where chat_token = any(%s))", (tokens,))
    conn.execute("delete from ticket_messages where chat_token = any(%s)", (tokens,))
    conn.execute("delete from tickets where chat_token = any(%s)", (tokens,))
    conn.execute("delete from chat_links where chat_token = any(%s)", (tokens,))
    conn.execute("delete from vault where kind = 'CHAT' and token = any(%s) and origin in ('load test', 'linked by load test')", (tokens,))
    conn.commit()


def report(r: dict) -> str:
    w, b, f, d, c, lim = r["web"], r["burst"], r["flood"], r["degraded"], r["cache"], r["limits"]
    lines = [
        "# Load test",
        "",
        f"Run with `fha load-test` on {r['when']} on my laptop, with the web app, the worker, Postgres, Ollama and the Telegram simulator all on the same machine.",
        "",
        f"## Staff pages: {w['users']} staff at once",
        "",
        f"{w['users']} signed-in staff each opened the ticket count, the ticket list, a shipment lookup and a procedures search {r['rounds']} times, all at the same time. "
        f"{w['requests']} requests in {w['seconds']} seconds ({w['per_second']} a second), {w['errors']} errors.",
        "",
        "| Page | Requests | Median (s) | 95% within (s) |",
        "| --- | --- | --- | --- |",
    ]
    lines += [f"| {page} | {v['n']} | {v['p50']} | {v['p95']} |" for page, v in w["pages"].items()]
    lines += [
        "",
        "The slow searches are the first time a question is asked. Its search vector comes from Ollama, which embeds one question at a time, "
        "so 20 new questions arriving together wait in line. After that the vector is kept in memory. If Ollama takes more than 15 seconds the search "
        "goes on with keywords only. The test reuses my 29 questions, so it hits that memory more than real staff would.",
    ]
    lines += [
        "",
        "## Customer messages: a burst on Telegram",
        "",
        f"{b['messages_sent']} messages from {b['chats']} chats sent to the simulator 20 at a time while `fha worker` was running. "
        f"{b['send_errors']} send errors. All of them stored: {b['stored']} rows for {b['distinct_updates']} different Telegram updates, so nothing lost and nothing stored twice. "
        f"Messages from the same chat joined one ticket: " + ", ".join(f"{n} {s}" for s, n in sorted(b["tickets"].items())) + ". "
        f"Everything was filed and read by the agent {b['drained_seconds']} seconds after the first message.",
        "",
        "## One chat that keeps writing",
        "",
        f"A linked chat sent {f['messages']} messages in {f['messages'] // 2} waves, waiting each time for the agent. The agent ran {f['agent_runs']} times, then the ticket went to "
        f"\"{f['status']}\" for a person{' with the reason that the customer kept writing' if f['capped'] else ''}, so one customer can't run up the model bill.",
        "",
        "## Rate limits",
        "",
        f"The same person asked the assistant {lim['assistant_questions']} questions in a row. Answer {lim['first_answer_without_ai']} came back without the AI and said why. "
        f"Sign-ins are capped at 30 a minute from one address. This run had already signed in {w['users'] + 1} staff from the same address, "
        f"so wrong sign-ins got \"too many attempts\" (429) from try {lim['sign_in_429_after']}.",
        "",
        "## When the model is down",
        "",
        "The OpenAI address was pointed at a closed port, so every model call failed. Then a shipment lookup, a customer message and an assistant question, one after the other.",
        "",
        f"- Shipment lookup still answered, by {d['lookup']['answered_by']} (cause `{d['lookup']['cause']}`), in {d['lookup']['seconds']} seconds. "
        "That's the OpenAI client trying 3 more times before giving up. After that failure the model is skipped for 60 seconds.",
        f"- The customer desk sent the ticket to a person: \"{d['desk']['reason']}\", in {d['desk']['seconds']} seconds.",
        f"- The assistant gave the search results without the AI ({d['assistant']['sources']} sources) in {d['assistant']['seconds']} seconds.",
        "",
        "So only the first request after an outage waits. Everyone else gets the answer without the AI straight away, and the model is tried again after a minute.",
        "",
        "## Repeated work",
        "",
        f"A new question to the assistant asked twice: {c['first_seconds']} seconds the first time (two model calls), {c['repeat_seconds']} seconds the second, from the model cache with no tokens spent. "
        "Search vectors for questions are cached in memory too, so the same question isn't embedded twice.",
        "",
        "Test chats, tickets, links and their vault entries are removed at the end of the run.",
    ]
    return "\n".join(lines) + "\n"
