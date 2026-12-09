from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.types.json import Jsonb

from fha import db
from fha.desk.inbox import import_contacts, link
from fha.privacy.mask import Masker
from fha.privacy.vault import PostgresVault
from fha.web import auth

ACTIVE = ("New", "Pending review", "Manual reply needed", "Approved")
MAX_REPLY = 4000


def can_work_on(user: dict, ticket: dict) -> bool:
    if user["role"] == "supervisor":
        return True
    return user["role"] == "ops" and ticket["assigned_to"] in (None, user["id"])


def visible_sql(user: dict) -> tuple[str, tuple]:
    if user["role"] == "supervisor":
        return "true", ()
    if user["role"] == "ops":
        return "(t.assigned_to is null or t.assigned_to = %s)", (user["id"],)
    return "false", ()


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
