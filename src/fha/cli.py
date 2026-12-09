import argparse
import sys
from pathlib import Path

from fha import settings


def cmd_profile(args) -> int:
    from fha import profiling

    config = settings.load()
    out_dir = config.work_dir / "profile"
    if args.what == "headers":
        print(profiling.profile_headers(config.data_dir, out_dir))
    elif args.what == "reference":
        print(profiling.profile_reference(config.data_dir, out_dir))
    else:
        for path in profiling.profile_full(config.data_dir, out_dir):
            print(path)
    return 0


def cmd_check_data(args) -> int:
    from fha import datacheck

    for line in datacheck.check(settings.load()):
        print(line)
    return 0


def cmd_split(args) -> int:
    from fha import split

    path = settings.PROJECT_DIR / "eval" / "split.csv"
    if path.exists() and not args.force:
        print(f"{path} already exists. The split is fixed once made; use --force only if the job list itself changed.")
        return 1
    rows = split.make_split(settings.load())
    split.write_split(rows, path)
    counts = {}
    for row in rows:
        counts[(row["stratum"], row["split"])] = counts.get((row["stratum"], row["split"]), 0) + 1
    for key in sorted(counts):
        print(*key, counts[key])
    print(path)
    return 0


def cmd_setup(args) -> int:
    from fha import setup_env

    print(setup_env.create_env(settings.PROJECT_DIR / ".env.example", settings.PROJECT_DIR / ".env"))
    return 0


def cmd_new_key(args) -> int:
    from fha import setup_env

    print(setup_env.new_key())
    return 0


def cmd_db_upgrade(args) -> int:
    from fha import db

    applied = db.upgrade(settings.load())
    print("applied: " + (", ".join(applied) if applied else "nothing, already up to date"))
    return 0


def _vocabulary(config):
    from fha.privacy import vocabulary

    return vocabulary.load_or_build(config.data_dir, config.work_dir)


def _local_names(config):
    from fha.privacy.local_names import LocalNames

    return LocalNames(config.local_llm_url, config.local_llm_model, config.work_dir / "cache" / "local_names.jsonl")


def cmd_vault_seed(args) -> int:
    from fha import db
    from fha.privacy.seed import seed
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    words = _vocabulary(config)
    with db.connect(config) as conn:
        vault = PostgresVault(config.vault_key, conn)
        counts = seed(vault, config.exports_dir, config.company_dir, words, config.as_of_date.year)
        conn.commit()
        kinds = {}
        for entry in vault.entries():
            kinds.setdefault(entry.kind, set()).add(entry.token)
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")
    print("vault tokens: " + ", ".join(f"{k} {len(v)}" for k, v in sorted(kinds.items())))
    return 0


def cmd_mask_export(args) -> int:
    from fha import db
    from fha.privacy.export import mask_sources
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    words = _vocabulary(config)
    with db.connect(config) as conn:
        vault = PostgresVault(config.vault_key, conn)
        masker = Masker(vault, words, names=_local_names(config))
        counts = mask_sources(masker, config.exports_dir, config.as_of_date.year, config.work_dir / "masked", config.company_email_domain)
        conn.commit()
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")
    return 0


def cmd_ingest(args) -> int:
    from fha import db
    from fha.ingest import ingest
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    db.upgrade(config)
    words = _vocabulary(config)
    with db.connect(config) as conn:
        vault = PostgresVault(config.vault_key, conn)
        masker = Masker(vault, words, names=_local_names(config))
        counts = ingest(conn, masker, config.exports_dir, config.as_of_date.year, config.work_dir, config.company_email_domain)
        conn.commit()
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")
    print("next: run 'fha extract-events' to put the email and remark events back (answers it has seen before come from the cache)")
    return 0


def _cloud(config, conn):
    from fha.llm import CloudModel
    from fha.privacy.guard import Guard
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    masker = Masker(PostgresVault(config.vault_key, conn), _vocabulary(config), learn=False)
    return CloudModel(config.llm_api_key, Guard(masker), conn)


def cmd_extract_events(args) -> int:
    from fha import db
    from fha.shipments.text_events import extract

    config = settings.load()
    db.upgrade(config)
    with db.connect(config) as conn:
        counts = extract(conn, _cloud(config, conn), args.model or config.llm_model, args.limit)
    for key in sorted(counts):
        print(f"{key}: {counts[key]}")
    return 0


def cmd_answer(args) -> int:
    from fha import db
    from fha.shipments import answer, report

    config = settings.load()
    with db.connect(config) as conn:
        job_no, problem = answer.find_job(conn, args.reference)
        if job_no is None:
            print(problem)
            return 1
        result = answer.build(conn, job_no, config.as_of_date, config.exports_dir, config.company_dir / "procedures")
        if not args.no_ai:
            from fha.shipments.pick import pick_cause

            result.pick = pick_cause(_cloud(config, conn), args.model or config.llm_model, result)
            conn.commit()
    print(report.render_text(result))
    return 0


def cmd_peek(args) -> int:
    from fha.privacy.peek import peek, test_references

    config = settings.load()
    hidden = test_references(settings.PROJECT_DIR, config.exports_dir)
    for line in peek(config.work_dir / "masked", args.what, args.n, _vocabulary(config), hidden, args.seed):
        print(line)
    return 0


def cmd_leak_test(args) -> int:
    from fha import db
    from fha.privacy import leaktest
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    words = _vocabulary(config)
    failed = False
    if args.canary:
        found, blocked, counts = leaktest.canary_run(config.data_dir, config.work_dir, words, config.as_of_date.year, _local_names(config))
        print("masked in the canary copy: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        print("canary values found in masked output: " + (", ".join(f"{k} x{v}" for k, v in sorted(found.items())) or "none"))
        print("egress guard findings on masked output: " + (", ".join(f"{k} x{v}" for k, v in sorted(blocked.items())) or "none"))
        failed = bool(found)
    paths = leaktest.tracked_files(settings.PROJECT_DIR)
    for folder in (config.work_dir / "masked", settings.PROJECT_DIR / "logs"):
        if folder.exists():
            paths += [p for p in folder.rglob("*") if p.is_file()]
    with db.connect(config) as conn:
        masker = Masker(PostgresVault(config.vault_key, conn), words, learn=False)
        report = leaktest.scan_paths(paths, masker)
        stored = leaktest.scan_database(conn, masker)
    print("database text that came from or goes to a model:")
    for name, (rows, found) in stored.items():
        print(f"  {name}: {rows} rows, " + (", ".join(f"{k} x{v}" for k, v in sorted(found.items())) or "nothing found"))
    print(f"scanned {len(paths)} files (repo files, masked output, logs) for vault values and ID, phone and email patterns")
    for path, found in sorted(report.items()):
        print(f"  {path}: " + ", ".join(f"{k} x{v}" for k, v in sorted(found.items())))
    if not report:
        print("  nothing found")
    leaked = any(found for _, found in stored.values())
    return 1 if failed or report or leaked else 0


def cmd_ocr(args) -> int:
    from collections import Counter

    from fha.readers import ocr

    if not ocr.tesseract_available():
        print("Tesseract is not installed here. Run this inside the Docker image: docker compose run --rm worker fha ocr")
        return 1
    config = settings.load()
    files = ocr.ocr_folder(config.exports_dir / "documents", config.work_dir / "ocr", args.limit)
    pages = [p for f in files for p in f.pages]
    print(f"scans: {len(files)}, failed: {sum(1 for f in files if f.error)}, pages: {len(pages)}")
    print("pages per scan: " + ", ".join(f"{k}: {v}" for k, v in sorted(Counter(len(f.pages) for f in files).items())))
    print("rotation: " + ", ".join(f"{k}: {v}" for k, v in sorted(Counter(p.rotation for p in pages).items())))
    print("page kind: " + ", ".join(f"{k or 'unknown'}: {v}" for k, v in sorted(Counter(p.kind for p in pages).items())))
    print(f"ID card pages: {sum(p.id_card for p in pages)}, pages with a face: {sum(p.face for p in pages)}")
    bands = Counter("90+" if p.confidence >= 90 else "75-90" if p.confidence >= 75 else "60-75" if p.confidence >= 60 else "under 60" for p in pages)
    print("mean word confidence: " + ", ".join(f"{k}: {v}" for k, v in sorted(bands.items())))
    print("bundles (more than one kind in a file): " + str(sum(1 for f in files if len({p.kind for p in f.pages if p.kind}) > 1)))
    print("read with: " + ", ".join(f"{k}: {v}" for k, v in sorted(Counter(p.method for p in pages).items())))
    print(f"still weak (under {ocr.WEAK_WORDS} confident words): {sum(1 for p in pages if not p.id_card and p.words - p.low_confidence_words < ocr.WEAK_WORDS)}")
    return 0


def cmd_add_staff(args) -> int:
    import getpass

    from fha import db
    from fha.web import auth

    config = settings.load()
    db.upgrade(config)
    password = getpass.getpass(f"Password for {args.username} (at least {auth.MIN_PASSWORD} characters): ")
    if password != getpass.getpass("Same password again: "):
        print("The two passwords are different. Nothing was saved.")
        return 1
    try:
        with db.connect(config) as conn:
            auth.add_staff(conn, args.username, password, args.role, args.name)
            auth.audit(conn, "cli", "staff added", "staff", args.username, {"role": args.role})
    except Exception as exc:
        print(f"Not saved: {exc}")
        return 1
    print(f"Added {args.username} as {args.role}.")
    return 0


def cmd_web(args) -> int:
    import uvicorn

    from fha import db
    from fha.web.app import create_app

    config = settings.load()
    db.upgrade(config)
    uvicorn.run(create_app(config), host=args.host, port=args.port)
    return 0


def cmd_kb_index(args) -> int:
    from collections import Counter

    from fha import db
    from fha.knowledge import build
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    db.upgrade(config)
    embedder = build.Embedder(config.local_llm_url, config.embedding_model)
    if not embedder.available():
        print(f"embedding model {config.embedding_model} not found in Ollama, so only keyword search will work. Run 'ollama pull {config.embedding_model}' and index again.")
        embedder = None
    out_dir = config.work_dir / "kb"
    with db.connect(config) as conn:
        from fha.privacy.guard import Guard

        vault, words = PostgresVault(config.vault_key, conn), _vocabulary(config)
        learner = Masker(vault, words, names=_local_names(config))
        final = Masker(vault, words, learn=False)
        found = build.sources(config.company_dir / "procedures", config.company_dir / "closed_cases")
        chunks = build.build_chunks(found, learner, final, out_dir)
        guard = Guard(final)
        flagged = sum(1 for c in chunks if guard.findings(f"{c.title} {c.heading} {c.text}"))
        build.store(conn, chunks)
        embedded = build.embed_missing(conn, embedder) if embedder else 0
        conn.commit()
    kinds = Counter((c.source, c.current) for c in chunks)
    print(f"procedure chunks: {kinds[('procedure', True)]} current, {kinds[('procedure', False)]} superseded (kept, never searched)")
    print(f"closed case chunks: {kinds[('case', True)]} from {len({c.doc_code for c in chunks if c.source == 'case'})} cases")
    print(f"embedded: {embedded}")
    print(f"chunks the privacy guard would still block: {flagged}")
    print(f"redacted copies for staff links: {out_dir}")
    return 0


def cmd_kb_embed(args) -> int:
    from fha import db
    from fha.knowledge import build

    config = settings.load()
    embedder = build.Embedder(config.local_llm_url, config.embedding_model)
    if not embedder.available():
        print(f"embedding model {config.embedding_model} not found in Ollama. Run 'ollama pull {config.embedding_model}' first.")
        return 1
    with db.connect(config) as conn:
        count = build.embed_missing(conn, embedder)
        conn.commit()
    print(f"embedded: {count}")
    return 0


def kb_tools(config, conn, use_ai: bool):
    from fha.knowledge.build import Embedder

    embedder = Embedder(config.local_llm_url, config.embedding_model)
    has_vectors = conn.execute("select exists (select 1 from kb_chunks where embedding is not null) as e").fetchone()["e"]
    embedder = embedder if has_vectors and embedder.available() else None
    return embedder, (_cloud(config, conn) if use_ai else None)


def cmd_ask(args) -> int:
    from fha import db
    from fha.knowledge.search import answer
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    with db.connect(config) as conn:
        question = Masker(PostgresVault(config.vault_key, conn), _vocabulary(config), learn=False).mask(args.question, "question").text
        embedder, model = kb_tools(config, conn, not args.no_ai)
        result = answer(conn, question, embedder, model, args.model or config.llm_model, args.keyword)
        conn.commit()
    print(f"({result.mode}, answer by {result.how})")
    print(result.text)
    for hit in result.cited:
        print(f"  - {hit.citation}: {hit.heading} -> {hit.link}")
    return 0


def cmd_kb_compare(args) -> int:
    import csv

    from fha import db
    from fha.knowledge.search import search

    config = settings.load()
    questions = list(csv.DictReader((settings.PROJECT_DIR / "eval" / "questions" / "kb_questions.csv").open(encoding="utf-8")))
    rows, totals = [], {}
    with db.connect(config) as conn:
        embedder, _ = kb_tools(config, conn, False)
        modes = [("keyword", True)] + ([("hybrid", False)] if embedder else [])
        for q in questions:
            expect = q["expect"].split()
            row = [q["question"], q["expect"]]
            for name, keyword_only in modes:
                hits = search(conn, q["question"], "procedure", embedder, 3, keyword_only)
                if expect == ["none"]:
                    ok = not hits and not search(conn, q["question"], "case", embedder, 3, keyword_only)
                    got = "nothing" if ok else (hits[0].citation if hits else "a case")
                else:
                    ok = any(h.doc_code == expect[0] and (len(expect) == 1 or h.section.startswith(expect[1])) for h in hits)
                    totals[name + " document"] = totals.get(name + " document", 0) + any(h.doc_code == expect[0] for h in hits)
                    got = hits[0].citation if hits else "nothing"
                totals[name] = totals.get(name, 0) + ok
                row += ["yes" if ok else "no", got]
            rows.append(row)
    header = ["question", "expected"] + [x for name, _ in modes for x in (f"{name} right", f"{name} top result")]
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)] + ["| " + " | ".join(r) + " |" for r in rows]
    real = sum(1 for q in questions if q["expect"] != "none")
    summary = "; ".join(f"{name}: {totals[name]} of {len(rows)} right, right document in the top 3 for {totals.get(name + ' document', 0)} of {real}" for name, _ in modes)
    out = settings.PROJECT_DIR / "eval" / "kb_compare.md"
    intro = "Right means the expected procedure (and section, when given) is in the top 3, or nothing is returned when nothing should match."
    out.write_text("\n\n".join(["# Procedure search: keyword versus hybrid", intro, summary, "\n".join(lines)]) + "\n", encoding="utf-8")
    print(summary)
    print(f"table written to {out}")
    return 0


def desk_tools(config):
    from fha.desk.agent import Tools

    def tools_for(conn):
        embedder, model = kb_tools(config, conn, True)
        return Tools(conn, model, config.llm_model, embedder, config.as_of_date, config.exports_dir, config.company_dir / "procedures")

    return tools_for


def cmd_purge(args) -> int:
    from fha import db
    from fha.llm import RUN_LOG
    from fha.privacy.retention import purge

    config = settings.load()
    with db.connect(config) as conn:
        removed = purge(conn, config.retention_days, config.log_retention_days, RUN_LOG)
    print(f"tickets older than {config.retention_days} days after they closed, model cache and run log older than {config.log_retention_days} days, expired sessions:")
    for name, count in removed.items():
        print(f"  {name}: {count} removed")
    return 0


def cmd_worker(args) -> int:
    import logging

    from fha import db
    from fha.desk import worker
    from fha.privacy.mask import Masker

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config = settings.load()
    db.upgrade(config)
    words = _vocabulary(config)
    worker.run(config, desk_tools(config), lambda vault: Masker(vault, words, names=_local_names(config)), once=args.once)
    return 0


def cmd_import_contacts(args) -> int:
    from fha import db
    from fha.desk.inbox import import_contacts
    from fha.privacy.vault import PostgresVault
    from fha.web import auth

    config = settings.load()
    db.upgrade(config)
    with db.connect(config) as conn:
        admin = conn.execute("select username from staff where username = %s and role = 'admin' and active", (args.admin.lower(),)).fetchone()
        if not admin:
            print("Give the username of an active admin with --admin. The import is recorded under that name.")
            return 1
        count = import_contacts(conn, config.company_dir / "telegram_contacts.csv", PostgresVault(config.vault_key, conn), admin["username"])
        auth.audit(conn, admin["username"], "chat links imported", "telegram_contacts", "", {"linked": count})
    print(f"chats linked: {count}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fha", description="Freight hold assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("setup", help="make .env from .env.example with new random secrets").set_defaults(func=cmd_setup)
    sub.add_parser("new-key", help="print a new random key for VAULT_KEY").set_defaults(func=cmd_new_key)
    sub.add_parser("db-upgrade", help="create or update the database tables").set_defaults(func=cmd_db_upgrade)
    sub.add_parser("vault-seed", help="load known names, phones and emails into the encrypted vault").set_defaults(func=cmd_vault_seed)
    sub.add_parser("ingest", help="read every source, mask the free text and load the facts into the database").set_defaults(func=cmd_ingest)
    events_cmd = sub.add_parser("extract-events", help="turn masked emails and remarks into dated events with the cloud model (cached)")
    events_cmd.add_argument("--model", help="model to use instead of LLM_MODEL")
    events_cmd.add_argument("--limit", type=int, help="only the first N messages, for a quick check")
    events_cmd.set_defaults(func=cmd_extract_events)
    answer_cmd = sub.add_parser("answer", help="why is this job held or charged: causes, D&D split, evidence and timeline (masked)")
    answer_cmd.add_argument("reference", help="job, B/L or container number")
    answer_cmd.add_argument("--no-ai", action="store_true", help="evidence, timeline and D&D only, without the model's pick")
    answer_cmd.add_argument("--model", help="model to use instead of LLM_MODEL")
    answer_cmd.set_defaults(func=cmd_answer)
    sub.add_parser("mask-export", help="write masked copies of emails, tracker and parties to work/masked").set_defaults(func=cmd_mask_export)

    peek_cmd = sub.add_parser("peek", help="print a veiled sample of masked rows, leaving out test jobs")
    peek_cmd.add_argument("what", choices=["emails", "tracker", "parties"])
    peek_cmd.add_argument("-n", type=int, default=5)
    peek_cmd.add_argument("--seed", type=int, default=1)
    peek_cmd.set_defaults(func=cmd_peek)

    ocr_cmd = sub.add_parser("ocr", help="read the scanned PDFs with Tesseract (inside Docker) and report counts")
    ocr_cmd.add_argument("--limit", type=int, default=None)
    ocr_cmd.set_defaults(func=cmd_ocr)

    leak = sub.add_parser("leak-test", help="look for personal data in repo files, masked output and logs")
    leak.add_argument("--canary", action="store_true", help="also plant made-up people in a copy of the data and check none get through")
    leak.set_defaults(func=cmd_leak_test)

    profile = sub.add_parser("profile", help="describe the data files by shape only, with no personal data")
    profile.add_argument("what", choices=["headers", "full", "reference"])
    profile.set_defaults(func=cmd_profile)

    check = sub.add_parser("check-data", help="read every export and company file and report counts and problems")
    check.set_defaults(func=cmd_check_data)

    make_split = sub.add_parser("split", help="make the fixed build/test split of jobs used for evaluation")
    make_split.add_argument("--force", action="store_true")
    make_split.set_defaults(func=cmd_split)
    staff_cmd = sub.add_parser("add-staff", help="add a staff account (asks for the password, never stored in plain text)")
    staff_cmd.add_argument("username")
    staff_cmd.add_argument("--role", required=True, choices=["ops", "supervisor", "admin"])
    staff_cmd.add_argument("--name", default="", help="name shown on the pages")
    staff_cmd.set_defaults(func=cmd_add_staff)
    sub.add_parser("kb-index", help="read, mask and index the procedures and closed cases").set_defaults(func=cmd_kb_index)
    ask_cmd = sub.add_parser("ask", help="ask the procedures and closed cases a question")
    ask_cmd.add_argument("question")
    ask_cmd.add_argument("--no-ai", action="store_true", help="only show the matching sections")
    ask_cmd.add_argument("--keyword", action="store_true", help="plain keyword search, for comparison")
    ask_cmd.add_argument("--model", default="")
    ask_cmd.set_defaults(func=cmd_ask)
    sub.add_parser("kb-embed", help="add local embeddings to indexed chunks that have none").set_defaults(func=cmd_kb_embed)
    load_cmd = sub.add_parser("load-test", help="many staff and customers at once, then the model switched off (needs web, worker and simulator running)")
    load_cmd.add_argument("--users", type=int, default=20)
    load_cmd.add_argument("--rounds", type=int, default=5)
    load_cmd.add_argument("--chats", type=int, default=30)
    load_cmd.add_argument("--username", default="test.ops")
    load_cmd.add_argument("--accounts", default=str(settings.PROJECT_DIR / "work" / "dev_accounts.txt"), help="file of 'username password' lines for test accounts")
    load_cmd.set_defaults(func=cmd_load_test)
    sub.add_parser("eval-sheets", help="write labelling sheets for the test jobs to work/eval/sheets").set_defaults(func=cmd_eval_sheets)
    eval_cmd = sub.add_parser("eval", help="run the test jobs and my own customer messages against each model")
    eval_cmd.add_argument("--label", default="before", help="folder name under eval/results, such as before or after")
    eval_cmd.add_argument("--models", default="rules,gpt-6-luna,gpt-5.6-luna")
    eval_cmd.add_argument("--rescore", action="store_true", help="score a saved run again with the current labels, without calling any model")
    eval_cmd.set_defaults(func=cmd_eval)
    sub.add_parser("kb-compare", help="compare keyword and hybrid search on eval/questions/kb_questions.csv").set_defaults(func=cmd_kb_compare)
    sub.add_parser("purge", help="delete closed tickets, cache and run log past their retention period (the worker also does this daily)").set_defaults(func=cmd_purge)
    worker_cmd = sub.add_parser("worker", help="poll Telegram, file tickets, draft replies, send approved ones, email reminders")
    worker_cmd.add_argument("--once", action="store_true", help="do one round and stop")
    worker_cmd.set_defaults(func=cmd_worker)
    contacts_cmd = sub.add_parser("import-contacts", help="link the chats in telegram_contacts.csv to their customers (once, recorded in the audit log)")
    contacts_cmd.add_argument("--admin", required=True, help="the admin doing the import")
    contacts_cmd.set_defaults(func=cmd_import_contacts)
    web_cmd = sub.add_parser("web", help="run the staff web app")
    web_cmd.add_argument("--host", default="127.0.0.1")
    web_cmd.add_argument("--port", type=int, default=8090)
    web_cmd.set_defaults(func=cmd_web)

    return parser


def cmd_eval_sheets(args) -> int:
    from fha import db
    from fha.evaluation.sheets import test_jobs, write_sheets
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    jobs = test_jobs(settings.PROJECT_DIR / "eval" / "split.csv")
    with db.connect(config) as conn:
        masker = Masker(PostgresVault(config.vault_key, conn), _vocabulary(config), learn=False)
        count = write_sheets(conn, jobs, masker, config.work_dir / "eval" / "sheets", settings.PROJECT_DIR / "eval" / "labels" / "test_labels.csv")
    print(f"wrote {count} labelling sheets to {config.work_dir / 'eval' / 'sheets'} and the label file eval/labels/test_labels.csv (kept if it was there)")
    return 0


def _eval_models(args, config, out_dir, labels_file):
    from fha import db
    from fha.desk.agent import Tools
    from fha.evaluation import run
    from fha.llm import CloudModel
    from fha.privacy.guard import Guard
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    with db.connect(config) as conn:
        guard = Guard(Masker(PostgresVault(config.vault_key, conn), _vocabulary(config), learn=False))
        embedder, _ = kb_tools(config, conn, False)

        def tools_for_model(name):
            model = None if name == "rules" else CloudModel(config.llm_api_key, guard, None)
            return Tools(conn, model, name, embedder, config.as_of_date, config.exports_dir, config.company_dir / "procedures")

        models = [m.strip() for m in args.models.split(",") if m.strip()]
        summaries = run.run(conn, config, tools_for_model, models, settings.PROJECT_DIR / "eval" / "split.csv",
                            settings.PROJECT_DIR / "eval" / "questions" / "desk_messages.csv", labels_file, out_dir, config.work_dir / "eval")
    return summaries, models


def cmd_eval(args) -> int:
    from fha.evaluation import run

    config = settings.load()
    out_dir = settings.PROJECT_DIR / "eval" / "results" / args.label
    labels_file = settings.PROJECT_DIR / "eval" / "labels" / "test_labels.csv"
    if args.rescore:
        summaries = run.rescore(out_dir, labels_file)
        models = [s["model"] for s in summaries]
    else:
        summaries, models = _eval_models(args, config, out_dir, labels_file)
    labelled = len(run.Labels.read(labels_file).rows)
    jobs = sum(1 for _ in (out_dir / models[0] / "jobs.csv").open(encoding="utf-8")) - 1
    cases = sum(1 for _ in (out_dir / models[0] / "desk.csv").open(encoding="utf-8")) - 1
    report = run.report_md(summaries, args.label, jobs, cases, labelled)
    (out_dir / "summary.md").write_text(report, encoding="utf-8")
    print(report)
    return 0


def cmd_load_test(args) -> int:
    import csv
    import json
    from datetime import date

    from fha import db
    from fha.evaluation import load
    from fha.privacy.guard import Guard
    from fha.privacy.mask import Masker
    from fha.privacy.vault import PostgresVault

    config = settings.load()
    accounts = dict(line.split() for line in Path(args.accounts).read_text(encoding="utf-8").strip().splitlines())
    password = accounts[args.username]
    with (settings.PROJECT_DIR / "eval" / "split.csv").open(encoding="utf-8", newline="") as f:
        build_jobs = [r["job_no"] for r in csv.DictReader(f) if r["split"] == "build"]
    with (settings.PROJECT_DIR / "eval" / "questions" / "kb_questions.csv").open(encoding="utf-8", newline="") as f:
        questions = [r["question"] for r in csv.DictReader(f)]
    base = config.app_base_url.rstrip("/")
    sim = config.telegram_api_base.rstrip("/")
    results = {"when": date.today().strftime("%d/%m/%Y"), "rounds": args.rounds}
    results["web"] = load.web_load(base, args.username, password, build_jobs, questions, args.users, args.rounds)
    results["limits"] = load.ai_limit(base, args.username, password, questions[0])
    with db.connect(config) as conn:
        vault = PostgresVault(config.vault_key, conn)
        owners = {r["job_no"]: r["customer"].removeprefix("[PARTY_").removesuffix("]") for r in conn.execute("select job_no, customer from jobs where job_no = any(%s)", (build_jobs,))}
        picked = build_jobs[:4]
        tokens = []
        try:
            results["burst"] = load.telegram_burst(conn, vault, sim, [(owners[j], j) for j in picked[:3]], args.chats, 3)
            tokens += results["burst"].pop("tokens")
            results["flood"] = load.flood(conn, vault, sim, owners[picked[3]], picked[3])
            tokens.append(results["flood"].pop("token"))
        finally:
            load.clean_up(conn, tokens)
        user = conn.execute("select id, role from staff where username = %s", (args.username,)).fetchone()
        guard = Guard(Masker(vault, _vocabulary(config), learn=False))
        results["degraded"] = load.degraded(conn, config, guard, dict(user), picked[0], owners[picked[0]], questions[0])
        results["cache"] = load.cached(conn, config, _cloud(config, conn), dict(user), questions[1])
        conn.execute("delete from sessions where staff_id = %s", (user["id"],))
        conn.commit()
    out = settings.PROJECT_DIR / "eval" / "load_test.md"
    out.write_text(load.report(results), encoding="utf-8")
    (config.work_dir / "load_test.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(out.read_text(encoding="utf-8"))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
