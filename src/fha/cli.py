import argparse
import sys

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
    print(f"scanned {len(paths)} files (repo files, masked output, logs) for vault values and ID, phone and email patterns")
    for path, found in sorted(report.items()):
        print(f"  {path}: " + ", ".join(f"{k} x{v}" for k, v in sorted(found.items())))
    if not report:
        print("  nothing found")
    return 1 if failed or report else 0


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
    web_cmd = sub.add_parser("web", help="run the staff web app")
    web_cmd.add_argument("--host", default="127.0.0.1")
    web_cmd.add_argument("--port", type=int, default=8090)
    web_cmd.set_defaults(func=cmd_web)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
