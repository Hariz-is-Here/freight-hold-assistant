import random
import re
import shutil
import subprocess
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from openpyxl import load_workbook

from fha.privacy.export import mask_sources
from fha.privacy.guard import Guard
from fha.privacy.mask import Masker
from fha.privacy.seed import seed
from fha.privacy.vault import MemoryVault
from fha.readers import tracker as tracker_reader

RESERVED_DOMAIN = re.compile(r"@(?:[\w-]+\.)*(?:example|invalid|test|localhost)(?:\.com|\.org|\.net)?$", re.I)
TEXT_SUFFIXES = {".txt", ".md", ".json", ".jsonl", ".csv", ".py", ".html", ".log", ".yml", ".yaml", ".toml", ".sql", ".j2", ".cfg", ".ini"}


def make_canaries(seed_value: int = 7) -> dict[str, str]:
    rng = random.Random(seed_value)

    def ic() -> str:
        born = date(1975, 1, 1) + timedelta(days=rng.randrange(0, 365 * 25))
        return f"{born:%y%m%d}-{rng.choice([1, 8, 10, 14]):02d}-{rng.randrange(1000, 9999)}"

    def mobile() -> str:
        return f"01{rng.randrange(2, 9)}-{rng.randrange(100, 999)} {rng.randrange(1000, 9999)}"

    known_phone = f"+60 1{rng.randrange(2, 9)}-{rng.randrange(100, 999)} {rng.randrange(1000, 9999)}"
    return {
        "known_company": "Kenari Ujian Enterprise",
        "known_contact": "Rekaan Kenari binti Ujian",
        "known_phone": known_phone,
        "known_phone_compact": "0" + re.sub(r"\D", "", known_phone)[2:],
        "known_email": "siti.kenari@canary.example",
        "known_address": f"No. {rng.randrange(2, 99)}, Jalan Kenari {rng.randrange(1, 9)}, {41000 + rng.randrange(900)} Klang, Selangor, Malaysia",
        "known_ic": ic(),
        "chat_id": str(rng.randrange(700000000, 799999999)),
        "sender_name": "Cubaan Kenari a/l Ujiandran",
        "sender_email": "ravi.kenari@canary.example",
        "greeting_name": "Kenari Sampel",
        "honorific_name": "Palsu Kenariwan",
        "signoff_name": "Norkenari Ujiani",
        "label_name": "Sampelia Kenarisah",
        "loose_phone": mobile(),
        "loose_ic": ic(),
        "loose_passport": "A" + "".join(str(rng.randrange(10)) for _ in range(8)),
        "loose_address": f"No. {rng.randrange(2, 99)}, Jalan Ujian {rng.randrange(1, 9)}, {42000 + rng.randrange(900)} Port Klang, Selangor",
        "free_text_name": "Kenarina Ujianti",
        "tracker_name": "Contohna Kenariyah",
        "tracker_phone": mobile(),
        "handler": "Kenari Staff Ujianto",
    }


def _eml(sender: str, subject: str, body: str) -> bytes:
    text = (
        f"From: {sender}\r\nTo: Import Desk <imports@selat-bestari.example>\r\nSubject: {subject}\r\n"
        f"Date: Wed, 18 Nov 2026 10:00:00 +0800\r\nMessage-ID: <canary-{abs(hash(subject))}@canary.example>\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body.replace("\n", "\r\n")
    )
    return text.encode("utf-8")


def build_canary_copy(data_dir: Path, target: Path, c: dict[str, str]) -> None:
    if target.exists():
        shutil.rmtree(target)
    exports, company = target / "exports", target / "company_files"
    (exports / "emails").mkdir(parents=True)
    company.mkdir(parents=True)
    for name in ("SE16_PTYMST.txt", "LEGACY_JOB_LIST.txt", "Ops_Tracker.xlsx"):
        shutil.copy2(data_dir / "exports" / name, exports / name)
    for path in (data_dir / "exports" / "emails").glob("*.eml"):
        shutil.copy2(path, exports / "emails" / path.name)
    shutil.copy2(data_dir / "company_files" / "telegram_contacts.csv", company / "telegram_contacts.csv")

    party = exports / "SE16_PTYMST.txt"
    raw = party.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    line = "\t".join(["K9001", c["known_company"], "LOCAL", "MY", c["known_address"], "", c["known_ic"], c["known_contact"], c["known_phone"], c["known_email"]])
    party.write_bytes(raw.rstrip(b"\r\n") + (newline + line + newline).encode("utf-8"))

    contacts = company / "telegram_contacts.csv"
    raw = contacts.read_bytes()
    line = ",".join([c["chat_id"], "K9001", c["known_company"], c["known_contact"], c["known_phone"]])
    contacts.write_bytes(raw.rstrip(b"\r\n") + (newline + line + newline).encode("utf-8"))

    (exports / "emails" / "canary_1.eml").write_bytes(
        _eml(
            f"{c['known_contact']} <{c['known_email']}>",
            f"IM260001 documents from {c['known_company']}",
            f"Hi {c['greeting_name']},\n\nPlease find our documents for IM260001. My IC is {c['loose_ic']} for the authorisation letter. "
            f"Encik {c['honorific_name']} will collect the DO. Please pass the originals to {c['free_text_name']} tomorrow. Our office is at {c['loose_address']}.\n\n"
            f"Regards,\n{c['signoff_name']}\n{c['known_company']}\nHP: {c['loose_phone']}\n",
        )
    )
    (exports / "emails" / "canary_2.eml").write_bytes(
        _eml(
            f"{c['sender_name']} <{c['sender_email']}>",
            "Re: permit status",
            f"Dear team,\n\nAttn: {c['label_name']}\nPassport no {c['loose_passport']}. Call me at {c['known_phone']}.\n\nThanks,\nCubaan\n",
        )
    )
    (exports / "emails" / "canary_3.eml").write_bytes(
        _eml(
            f"Rekaan Kenari <{c['known_email']}>",
            "Kontena masih tahan",
            f"Salam Puan {c['tracker_name']},\n\nKontena untuk IM260001 masih tahan. Sila hubungi saya di {c['known_phone_compact']}. "
            f"IC saya {c['known_ic']}.\n\nTerima kasih,\n{c['known_contact']}\n",
        )
    )

    book = exports / "Ops_Tracker.xlsx"
    wb = load_workbook(book)
    ws = wb.worksheets[-1]
    rows = list(ws.iter_rows(values_only=True))
    header_index = next(i for i, row in enumerate(rows[:8]) if any(str(v or "").lower().startswith("job") for v in row))
    roles = {}
    for col, name in enumerate(rows[header_index]):
        role = tracker_reader._role(name)
        if role and role not in roles:
            roles[role] = col
    if "handler" not in roles:
        roles["handler"] = len(rows[header_index]) - 1
    values = [None] * len(rows[header_index])
    values[roles["job"]] = "IM260001"
    if "party" in roles:
        values[roles["party"]] = c["known_company"]
    remark = f"call Puan {c['tracker_name']} at {c['tracker_phone']}, IC {c['loose_ic']}"
    if "status_remarks" in roles:
        values[roles["status_remarks"]] = "HLD - " + remark
    else:
        values[roles.get("remarks", roles.get("status"))] = remark
    values[roles["handler"]] = c["handler"]
    ws.append(values)
    wb.save(book)
    wb.close()


def _probes(c: dict[str, str]) -> dict[str, re.Pattern]:
    probes = {}
    for key, value in c.items():
        digits = re.sub(r"\D", "", value)
        if key in ("chat_id",) or (len(digits) >= 7 and not re.search(r"[A-Za-z]{2}", value)):
            if digits.startswith("60"):
                digits = digits[2:]
            probes[key] = re.compile(r"[\s-]?".join(digits[-9:]))
        else:
            probes[key] = re.compile(re.escape(value), re.I)
    probes["any 'kenari' fragment"] = re.compile(r"kenari", re.I)
    probes["any 'ujian' fragment"] = re.compile(r"ujian", re.I)
    return probes


def canary_run(data_dir: Path, work_dir: Path, vocabulary: frozenset[str], year: int, names=None) -> tuple[Counter, Counter, Counter]:
    canaries = make_canaries()
    copy = work_dir / "canary" / "data"
    out = work_dir / "canary" / "out"
    build_canary_copy(data_dir, copy, canaries)
    vault = MemoryVault()
    seed(vault, copy / "exports", copy / "company_files", vocabulary, year)
    masker = Masker(vault, vocabulary, names=names)
    counts = mask_sources(masker, copy / "exports", year, out)
    found = Counter()
    guard = Guard(Masker(vault, vocabulary, learn=False))
    blocked = Counter()
    for path in sorted(out.glob("*.jsonl")):
        text = path.read_text(encoding="utf-8")
        for key, probe in _probes(canaries).items():
            hits = len(probe.findall(text))
            if hits:
                found[key] += hits
        for line in text.splitlines():
            blocked.update(guard.findings(line))
    return found, blocked, counts


def scan_paths(paths: list[Path], masker: Masker) -> dict[str, Counter]:
    report = {}
    for path in paths:
        if path.suffix.lower() not in TEXT_SUFFIXES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        found = _found(text, masker)
        if found:
            report[str(path)] = found
    return report


DATABASE_TEXT = {
    "kb_chunks (what is embedded and indexed)": "select text from kb_chunks",
    "model_cache (model answers)": "select output::text from model_cache",
    "events (read from emails and remarks by the model)": "select concat_ws(' ', summary, quote) from events",
    "messages (stored emails and remarks)": "select concat_ws(' ', subject, body) from messages",
    "ticket_messages (customer messages)": "select text from ticket_messages",
    "tickets (drafts and hand-over reasons)": "select concat_ws(' ', draft, manual_reason, sources::text) from tickets",
    "ticket_changes (edits and reasons)": "select concat_ws(' ', before, after, reason) from ticket_changes",
}


def _found(text: str, masker: Masker) -> Counter:
    return Counter(
        span.kind
        for span in masker.find(text, noisy=True)
        if span.layer != "rule" and not (span.kind == "EMAIL" and RESERVED_DOMAIN.search(span.value))
    )


def scan_database(conn, masker: Masker) -> dict[str, tuple[int, Counter]]:
    report = {}
    for name, sql in DATABASE_TEXT.items():
        rows, found = 0, Counter()
        for row in conn.execute(sql):
            text = next(iter(row.values())) or ""
            rows += 1
            found.update(_found(text, masker))
        report[name] = (rows, found)
    return report


def tracked_files(project_dir: Path) -> list[Path]:
    result = subprocess.run(["git", "ls-files"], cwd=project_dir, capture_output=True, text=True, check=False)
    return [project_dir / line for line in result.stdout.splitlines() if line.strip()]
