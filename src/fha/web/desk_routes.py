from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.types.json import Jsonb

from fha import db
from fha.desk.access import can_work_on, visible_sql
from fha.web import limits
from fha.desk.inbox import import_contacts, link
from fha.privacy.mask import Masker
from fha.privacy.vault import PostgresVault
from fha.web import auth

ACTIVE = ("New", "Pending review", "Manual reply needed", "Approved")
MAX_REPLY = 4000


def add_desk_routes(app: FastAPI, config, templates, current_user, to_signin, vocabulary) -> None:
    def refuse(message: str, code: int = 403) -> Response:
        return Response(message, status_code=code)

    def ticket_or_none(conn, ticket_id: int, user: dict):
        ticket = conn.execute("select * from tickets where id = %s", (ticket_id,)).fetchone()
        return ticket if ticket and can_work_on(user, ticket) else None

    @app.get("/tickets/count")
    def waiting(request: Request):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return JSONResponse({"waiting": 0}, status_code=401)
            where, params = visible_sql(user)
            n = conn.execute(f"select count(*) as n from tickets t where t.status = 'Pending review' and {where}", params).fetchone()["n"]
        return JSONResponse({"waiting": n})

    @app.get("/tickets", response_class=HTMLResponse)
    def tickets(request: Request, status: str = ""):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if user["role"] == "admin":
                return refuse("Admins link chats and manage users. Tickets are for operations staff and supervisors.")
            where, params = visible_sql(user)
            statuses = (status,) if status else ACTIVE
            rows = conn.execute(
                f"""select t.id, t.status, t.job_no, t.intent, t.language, t.manual_reason, t.created_at, t.updated_at, s.username as assignee,
                           (select left(text, 90) from ticket_messages m where m.ticket_id = t.id and m.direction = 'in' order by m.id desc limit 1) as last_message
                    from tickets t left join staff s on s.id = t.assigned_to
                    where t.status = any(%s) and {where} order by t.status = 'Pending review' desc, t.updated_at desc limit 200""",
                (list(statuses), *params),
            ).fetchall()
        return templates.TemplateResponse(request, "tickets.html", {"user": user, "rows": rows, "status": status})

    @app.get("/tickets/{ticket_id}", response_class=HTMLResponse)
    def ticket_page(request: Request, ticket_id: int, names: int = 0):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            ticket = ticket_or_none(conn, ticket_id, user)
            if not ticket:
                return refuse("No such ticket, or it is assigned to someone else.", 404)
            messages = conn.execute("select direction, text, sent_at from ticket_messages where ticket_id = %s order by sent_at, id", (ticket_id,)).fetchall()
            changes = conn.execute("select actor, action, before, after, reason, at from ticket_changes where ticket_id = %s order by id", (ticket_id,)).fetchall()
            staff = conn.execute("select id, username from staff where role in ('ops', 'supervisor') and active order by username").fetchall() if user["role"] == "supervisor" else []
            draft = ticket["draft"]
            if names:
                vault = PostgresVault(config.vault_key, conn)
                messages = [{**m, "text": vault.reveal(m["text"])} for m in messages]
                draft = vault.reveal(draft)
            auth.audit(conn, user["username"], "names shown" if names else "ticket opened", "ticket", str(ticket_id))
        return templates.TemplateResponse(request, "ticket.html", {"user": user, "t": ticket, "draft": draft, "messages": messages, "changes": changes, "staff": staff, "names": names})

    def act(request: Request, ticket_id: int, csrf: str, handler):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if csrf != user["csrf"]:
                return refuse("The form expired. Go back, reload the page and try again.", 400)
            ticket = conn.execute("select * from tickets where id = %s for update", (ticket_id,)).fetchone()
            if not ticket or not can_work_on(user, ticket):
                return refuse("You can't act on this ticket.")
            problem = handler(conn, user, ticket)
            if problem:
                conn.rollback()
                return refuse(problem, 409)
            conn.execute("update tickets set updated_at = now() where id = %s", (ticket_id,))
        return RedirectResponse(f"/tickets/{ticket_id}", status_code=303)

    @app.post("/tickets/{ticket_id}/approve")
    def approve(request: Request, ticket_id: int, csrf: str = Form(""), text: str = Form("")):
        def handler(conn, user, ticket):
            if ticket["status"] not in ("Pending review", "Manual reply needed"):
                return f"This ticket is {ticket['status']}, so it can't be approved."
            if not ticket["party_id"]:
                return "The chat isn't linked to a customer, so nothing can be sent to it. Ask an admin to link it first."
            if not text.strip() or len(text) > MAX_REPLY:
                return f"The reply must have text and be at most {MAX_REPLY} characters."
            masked = Masker(PostgresVault(config.vault_key, conn), vocabulary, learn=False).mask(text.strip(), "staff reply").text
            if masked != ticket["draft"]:
                conn.execute("insert into ticket_changes (ticket_id, actor, action, before, after) values (%s, %s, 'edited', %s, %s)", (ticket_id, user["username"], ticket["draft"], masked))
            added = conn.execute("insert into outbox (ticket_id, chat_token, text) values (%s, %s, %s) on conflict (ticket_id) do nothing", (ticket_id, ticket["chat_token"], masked)).rowcount
            if not added:
                return "This ticket already has an approved reply."
            conn.execute("update tickets set status = 'Approved', draft = %s, assigned_to = coalesce(assigned_to, %s) where id = %s", (masked, user["id"], ticket_id))
            conn.execute("insert into ticket_changes (ticket_id, actor, action, after) values (%s, %s, 'approved', %s)", (ticket_id, user["username"], masked))
            auth.audit(conn, user["username"], "reply approved", "ticket", str(ticket_id), {"edited": masked != ticket["draft"]})
            return ""
        return act(request, ticket_id, csrf, handler)

    @app.post("/tickets/{ticket_id}/reject")
    def reject(request: Request, ticket_id: int, csrf: str = Form(""), reason: str = Form("")):
        def handler(conn, user, ticket):
            if ticket["status"] not in ("Pending review", "Manual reply needed", "New"):
                return f"This ticket is {ticket['status']}, so it can't be rejected."
            if not reason.strip():
                return "Give a reason for rejecting."
            conn.execute("update tickets set status = 'Rejected', assigned_to = coalesce(assigned_to, %s) where id = %s", (user["id"], ticket_id))
            conn.execute("insert into ticket_changes (ticket_id, actor, action, before, reason) values (%s, %s, 'rejected', %s, %s)", (ticket_id, user["username"], ticket["draft"], reason.strip()[:1000]))
            auth.audit(conn, user["username"], "reply rejected", "ticket", str(ticket_id))
            return ""
        return act(request, ticket_id, csrf, handler)

    @app.post("/tickets/{ticket_id}/take")
    def take(request: Request, ticket_id: int, csrf: str = Form("")):
        def handler(conn, user, ticket):
            conn.execute("update tickets set assigned_to = %s where id = %s", (user["id"], ticket_id))
            conn.execute("insert into ticket_changes (ticket_id, actor, action) values (%s, %s, 'took the ticket')", (ticket_id, user["username"]))
            return ""
        return act(request, ticket_id, csrf, handler)

    @app.post("/tickets/{ticket_id}/close")
    def close(request: Request, ticket_id: int, csrf: str = Form("")):
        def handler(conn, user, ticket):
            conn.execute("update tickets set status = 'Closed' where id = %s", (ticket_id,))
            conn.execute("insert into ticket_changes (ticket_id, actor, action) values (%s, %s, 'closed')", (ticket_id, user["username"]))
            return ""
        return act(request, ticket_id, csrf, handler)

    @app.post("/tickets/{ticket_id}/assign")
    def assign(request: Request, ticket_id: int, csrf: str = Form(""), staff_id: int = Form(0)):
        def handler(conn, user, ticket):
            if user["role"] != "supervisor":
                return "Only a supervisor can reassign tickets."
            target = conn.execute("select username from staff where id = %s and role in ('ops', 'supervisor') and active", (staff_id,)).fetchone()
            if not target:
                return "No such staff member."
            conn.execute("update tickets set assigned_to = %s, reminder_sent_at = null where id = %s", (staff_id, ticket_id))
            conn.execute("insert into ticket_changes (ticket_id, actor, action, after) values (%s, %s, 'reassigned', %s)", (ticket_id, user["username"], target["username"]))
            return ""
        return act(request, ticket_id, csrf, handler)

    @app.get("/admin/chats", response_class=HTMLResponse)
    def chats(request: Request, show: int = 0):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if user["role"] != "admin":
                return refuse("Only an admin can link chats.")
            vault = PostgresVault(config.vault_key, conn)
            links = conn.execute("select chat_token, party_id, linked_by, linked_at, active from chat_links order by linked_at desc").fetchall()
            unlinked = conn.execute(
                "select chat_token, count(*) as messages, max(sent_at) as last from ticket_messages m where direction = 'in' and not exists (select 1 from chat_links l where l.chat_token = m.chat_token and l.active) group by chat_token order by last desc"
            ).fetchall()
            reveal = (lambda token: vault.value_of(token) or token) if show else (lambda token: token)
            links = [{**r, "chat": reveal(r["chat_token"]), "customer": vault.reveal(f"[PARTY_{r['party_id']}]") if show else f"[PARTY_{r['party_id']}]"} for r in links]
            unlinked = [{**r, "chat": reveal(r["chat_token"])} for r in unlinked]
            if show:
                auth.audit(conn, user["username"], "chat ids shown", "chat_links")
        return templates.TemplateResponse(request, "chats.html", {"user": user, "links": links, "unlinked": unlinked, "show": show})

    def admin_action(request: Request, csrf: str, handler):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if user["role"] != "admin":
                return refuse("Only an admin can link chats.")
            if csrf != user["csrf"]:
                return refuse("The form expired. Reload the page and try again.", 400)
            problem = handler(conn, user, PostgresVault(config.vault_key, conn))
            if problem:
                conn.rollback()
                return refuse(problem, 409)
        return RedirectResponse("/admin/chats", status_code=303)

    @app.post("/admin/chats/link")
    def link_chat(request: Request, csrf: str = Form(""), chat_id: str = Form(""), party_id: str = Form("")):
        def handler(conn, user, vault):
            chat, party = chat_id.strip(), party_id.strip().upper()
            if not chat.lstrip("-").isdigit():
                return "A Telegram chat id is a number."
            if not conn.execute("select 1 from jobs where customer = %s limit 1", (f"[PARTY_{party}]",)).fetchone():
                return f"No shipments found for party {party}. Check the party id."
            token = link(conn, vault, chat, party, user["username"])
            auth.audit(conn, user["username"], "chat linked", "chat", token, {"party_id": party})
            return ""
        return admin_action(request, csrf, handler)

    @app.post("/admin/chats/unlink")
    def unlink_chat(request: Request, csrf: str = Form(""), chat_token: str = Form("")):
        def handler(conn, user, vault):
            if not conn.execute("update chat_links set active = false where chat_token = %s", (chat_token,)).rowcount:
                return "No such link."
            auth.audit(conn, user["username"], "chat unlinked", "chat", chat_token)
            return ""
        return admin_action(request, csrf, handler)

    @app.post("/admin/chats/import")
    def import_chats(request: Request, csrf: str = Form("")):
        def handler(conn, user, vault):
            count = import_contacts(conn, config.company_dir / "telegram_contacts.csv", vault, user["username"])
            auth.audit(conn, user["username"], "chat links imported", "telegram_contacts", "", {"linked": count})
            return ""
        return admin_action(request, csrf, handler)


def add_staff_tools(app: FastAPI, config, templates, current_user, to_signin, vocabulary, kb_tools) -> None:
    @app.get("/chat", response_class=HTMLResponse)
    def chat_page(request: Request):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
        return templates.TemplateResponse(request, "chat.html", {"user": user, "q": "", "answer": None})

    @app.post("/chat", response_class=HTMLResponse)
    def chat(request: Request, csrf: str = Form(""), q: str = Form(""), names: str = Form("")):
        from fha.desk.chatbot import ask

        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if csrf != user["csrf"]:
                return Response("The form expired. Reload the page and try again.", status_code=400)
            vault = PostgresVault(config.vault_key, conn)
            question = Masker(vault, vocabulary, learn=False).mask(q.strip()[:500], "staff question").text
            use_ai = limits.AI_CALLS.allow(str(user["id"]))
            embedder, model = kb_tools(config, conn, use_ai)
            result = ask(conn, user, question, model, config.llm_model, embedder, config.review_reminder_minutes) if question else None
            if result and not use_ai:
                result.text = limits.AI_NOTE + " " + result.text
            if result and names:
                result.text = vault.reveal(result.text)
            auth.audit(conn, user["username"], "assistant question", "question", "", {"question": question, "names shown": bool(names)})
        return templates.TemplateResponse(request, "chat.html", {"user": user, "q": q.strip(), "answer": result, "names": names})

    @app.get("/supervisor", response_class=HTMLResponse)
    def supervisor(request: Request):
        with db.connect(config) as conn:
            user = current_user(request, conn)
            if not user:
                return to_signin()
            if user["role"] != "supervisor":
                return Response("Only supervisors see this page.", status_code=403)
            minutes = config.review_reminder_minutes
            statuses = conn.execute("select status, count(*) as n from tickets group by status order by n desc").fetchall()
            times = conn.execute(
                """with t as (
                       select extract(epoch from o.sent_at - t.created_at) / 60 as to_sent,
                              extract(epoch from t.drafted_at - t.created_at) / 60 as to_draft,
                              extract(epoch from (select min(c.at) from ticket_changes c where c.ticket_id = t.id and c.action = 'approved') - t.drafted_at) / 60 as review
                       from tickets t join outbox o on o.ticket_id = t.id where o.status = 'sent')
                   select count(*) as n,
                          round(percentile_cont(0.5) within group (order by to_sent)::numeric, 1) as sent_median,
                          round(percentile_cont(0.9) within group (order by to_sent)::numeric, 1) as sent_p90,
                          round(percentile_cont(0.5) within group (order by to_draft)::numeric, 1) as draft_median,
                          round(percentile_cont(0.5) within group (order by review)::numeric, 1) as review_median
                   from t"""
            ).fetchone()
            intents = conn.execute("select coalesce(nullif(intent, ''), 'not read') as intent, count(*) as n from tickets group by 1 order by n desc").fetchall()
            handovers = conn.execute(
                """select case when manual_reason ilike '%%not linked%%' then 'chat not linked'
                               when manual_reason ilike '%%instructions%%' then 'message tried to instruct the system'
                               when manual_reason ilike '%%not a shipment of this customer%%' then 'reference not this customer''s'
                               when manual_reason ilike '%%more than one shipment%%' then 'more than one shipment'
                               when manual_reason ilike '%%failed the checks%%' then 'draft failed the checks'
                               when manual_reason ilike '%%AI not%%' or manual_reason ilike '%%switched off%%' then 'AI not available'
                               when manual_reason ilike 'sending stopped%%' then 'sending stopped by the link check'
                               else 'agent: evidence not enough' end as reason, count(*) as n
                   from tickets where manual_reason <> '' group by 1 order by n desc"""
            ).fetchall()
            causes = conn.execute(
                """select e.cause, count(distinct e.job_no) as jobs from events e
                   where e.cause <> '' and e.job_no in (select job_no from tickets where job_no is not null)
                   group by e.cause order by jobs desc limit 10"""
            ).fetchall()
            overdue = conn.execute(
                """select t.id, t.job_no, s.username, round(extract(epoch from now() - t.drafted_at) / 60) as waited from tickets t left join staff s on s.id = t.assigned_to
                   where t.status = 'Pending review' and t.drafted_at < now() - make_interval(mins => %s) order by t.drafted_at""",
                (minutes,),
            ).fetchall()
            decisions = conn.execute(
                """select c.ticket_id, c.actor, c.action, c.reason, c.at,
                          exists (select 1 from ticket_changes e where e.ticket_id = c.ticket_id and e.action = 'edited') as edited
                   from ticket_changes c where c.action in ('approved', 'rejected') order by c.at desc limit 20"""
            ).fetchall()
            stuck = conn.execute("select ticket_id, status, error, created_at from outbox where status in ('sending', 'blocked') order by created_at").fetchall()
        return templates.TemplateResponse(request, "supervisor.html", {
            "user": user, "statuses": statuses, "times": times, "intents": intents, "handovers": handovers,
            "causes": causes, "overdue": overdue, "decisions": decisions, "stuck": stuck, "minutes": minutes,
        })
