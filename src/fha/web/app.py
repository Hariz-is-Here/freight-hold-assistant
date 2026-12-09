import json
import re
from pathlib import Path
from urllib.parse import quote

import pymupdf
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from fha import db, settings
from fha.privacy.vault import PostgresVault
from fha.shipments import answer, report
from fha.web import auth, limits

HERE = Path(__file__).parent
COOKIE = "fha_session"
SAFE_NAME = re.compile(r"^[\w.\-]+\.(pdf|eml)$")
EVIDENCE = re.compile(r"documents/([\w.\-]+\.pdf)(?: page (\d+))?|email ([\w.\-]+\.eml)|\b([\w.\-]+\.pdf)\b")
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


def safe_name(name: str) -> bool:
    return bool(SAFE_NAME.match(name)) and Path(name).name == name


def link_evidence(line: str) -> Markup:
    out, last = [], 0
    for m in EVIDENCE.finditer(line):
        out.append(escape(line[last : m.start()]))
        if m.group(3):
            href = f"/message/{quote(m.group(3))}"
        else:
            name = m.group(1) or m.group(4)
            href = f"/doc/{quote(name)}" + (f"#page={m.group(2)}" if m.group(2) else "")
        out.append(Markup('<a href="{}" target="_blank" rel="noopener">{}</a>').format(href, m.group(0)))
        last = m.end()
    out.append(escape(line[last:]))
    return Markup("").join(out)


def sections(text: str) -> tuple[list[str], list[tuple[str, list[tuple[int, str]]]]]:
    blocks = [b for b in text.split("\n\n") if b.strip()]
    head = blocks[0].splitlines() if blocks else []
    out = []
    for block in blocks[1:]:
        lines = block.splitlines()
        rows = [((len(l) - len(l.lstrip(" "))) // 2, l.strip()) for l in lines[1:] if l.strip()]
        out.append((lines[0].strip(), rows))
    return head, out


def redacted_pdf(path: Path, id_pages: set[int]) -> bytes:
    with pymupdf.open(path) as pdf:
        for number in id_pages:
            if number <= len(pdf):
                page = pdf[number - 1]
                page.add_redact_annot(page.rect, text="ID card copy removed", fill=(0, 0, 0), text_color=(1, 1, 1))
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE)
        return pdf.tobytes()


def id_pages(work_dir: Path, name: str) -> set[int]:
    cache = work_dir / "ocr" / (Path(name).stem + ".json")
    if not cache.exists():
        return set()
    return {p["page"] for p in json.loads(cache.read_text(encoding="utf-8"))["pages"] if p["id_card"] or p["face"]}


def create_app(config: settings.Settings | None = None) -> FastAPI:
    config = config or settings.load()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["evidence"] = link_evidence

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    def signed_in(request: Request, conn):
        token = request.cookies.get(COOKIE)
        return auth.current(conn, token) if token else None

    def to_signin() -> RedirectResponse:
        return RedirectResponse("/signin", status_code=303)

    @app.get("/")
    def home():
        return RedirectResponse("/lookup", status_code=303)

    @app.get("/signin", response_class=HTMLResponse)
    def signin_page(request: Request):
        return templates.TemplateResponse(request, "signin.html", {"error": ""})

    @app.post("/signin")
    def signin(request: Request, username: str = Form(...), password: str = Form(...)):
        if not limits.SIGN_IN.allow(request.client.host if request.client else "unknown"):
            return Response("Too many sign-in attempts from this address. Wait a minute and try again.", status_code=429)
        with db.connect(config) as conn:
            token = auth.sign_in(conn, username, password)
            auth.audit(conn, username.strip().lower(), "sign in" if token else "sign in failed")
        if not token:
            return templates.TemplateResponse(request, "signin.html", {"error": "Wrong username or password, or the account is locked for 15 minutes after 5 failed tries."}, status_code=401)
        response = RedirectResponse("/lookup", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=config.app_base_url.startswith("https"), max_age=auth.SESSION_HOURS * 3600)
        return response

    @app.post("/signout")
    def signout(request: Request, csrf: str = Form("")):
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if user and csrf == user["csrf"]:
                auth.sign_out(conn, request.cookies[COOKIE])
                auth.audit(conn, user["username"], "sign out")
        response = to_signin()
        response.delete_cookie(COOKIE)
        return response

    @app.get("/lookup", response_class=HTMLResponse)
    def lookup(request: Request, q: str = "", names: int = 0, ai: int = 0):
        if not request.cookies.get(COOKIE):
            return to_signin()
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if not user:
                return to_signin()
            context = {"user": user, "q": q.strip(), "names": names, "ai": ai, "problem": "", "head": [], "sections": [], "ai_note": ""}
            if context["q"]:
                job_no, problem = answer.find_job(conn, context["q"])
                if job_no is None:
                    context["problem"] = problem
                else:
                    result = answer.build(conn, job_no, config.as_of_date, config.exports_dir, config.company_dir / "procedures")
                    if ai and not limits.AI_CALLS.allow(str(user["id"])):
                        ai, context["ai_note"] = 0, limits.AI_NOTE
                    if ai:
                        from fha.cli import _cloud
                        from fha.shipments.pick import pick_cause

                        result.pick = pick_cause(_cloud(config, conn), config.llm_model, result)
                    text = report.render_text(result)
                    if names:
                        text = PostgresVault(config.vault_key, conn).reveal(text)
                    auth.audit(conn, user["username"], "names shown" if names else "lookup", "job", job_no, {"query": context["q"]})
                    context["job_no"] = job_no
                    context["head"], context["sections"] = sections(text)
        return templates.TemplateResponse(request, "lookup.html", context)

    @app.get("/doc/{name}")
    def document(request: Request, name: str):
        folder = config.exports_dir / "documents"
        if not request.cookies.get(COOKIE):
            return to_signin()
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if not user:
                return to_signin()
            if not safe_name(name) or not (folder / name).is_file():
                return Response("No such document", status_code=404)
            hidden = id_pages(config.work_dir, name) if name.lower().startswith("scan_") else set()
            auth.audit(conn, user["username"], "document opened", "document", name, {"pages removed": sorted(hidden)})
        body = redacted_pdf(folder / name, hidden) if hidden else (folder / name).read_bytes()
        return Response(body, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})

    @app.get("/message/{name}", response_class=HTMLResponse)
    def message(request: Request, name: str, names: int = 0):
        if not request.cookies.get(COOKIE):
            return to_signin()
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if not user:
                return to_signin()
            row = conn.execute("select source, sent, subject, body from messages where source = %s", (f"email {name}",)).fetchone() if safe_name(name) else None
            if row is None:
                return Response("No such email", status_code=404)
            subject, body = row["subject"], row["body"]
            if names:
                vault = PostgresVault(config.vault_key, conn)
                subject, body = vault.reveal(subject), vault.reveal(body)
            auth.audit(conn, user["username"], "names shown" if names else "email opened", "email", name)
        return templates.TemplateResponse(request, "message.html", {"user": user, "name": name, "names": names, "sent": row["sent"], "subject": subject, "body": body})

    @app.get("/kb", response_class=HTMLResponse)
    def kb_page(request: Request, q: str = "", ai: int = 0):
        if not request.cookies.get(COOKIE):
            return to_signin()
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if not user:
                return to_signin()
            context = {"user": user, "q": q.strip(), "ai": ai, "result": None}
            if context["q"]:
                from fha.cli import _vocabulary, kb_tools
                from fha.knowledge.search import answer
                from fha.privacy.mask import Masker

                question = Masker(PostgresVault(config.vault_key, conn), _vocabulary(config), learn=False).mask(context["q"][:500], "question").text
                use_ai = bool(ai) and limits.AI_CALLS.allow(str(user["id"]))
                context["ai_note"] = limits.AI_NOTE if ai and not use_ai else ""
                embedder, model = kb_tools(config, conn, use_ai)
                context["result"] = answer(conn, question, embedder, model, config.llm_model)
                auth.audit(conn, user["username"], "knowledge question", "question", "", {"question": question, "found": context["result"].found})
        return templates.TemplateResponse(request, "kb.html", context)

    @app.get("/kb/{name}")
    def kb_file(request: Request, name: str):
        if not request.cookies.get(COOKIE):
            return to_signin()
        path = config.work_dir / "kb" / name
        with db.connect(config) as conn:
            user = signed_in(request, conn)
            if not user:
                return to_signin()
            if not safe_name(name) or not name.endswith(".pdf") or not path.is_file():
                return Response("No such document", status_code=404)
            auth.audit(conn, user["username"], "knowledge document opened", "document", name)
        return Response(path.read_bytes(), media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})

    from fha.cli import _vocabulary
    from fha.web.desk_routes import add_desk_routes

    from fha.cli import kb_tools
    from fha.web.desk_routes import add_staff_tools

    add_desk_routes(app, config, templates, signed_in, to_signin, _vocabulary(config))
    add_staff_tools(app, config, templates, signed_in, to_signin, _vocabulary(config), kb_tools)
    return app
