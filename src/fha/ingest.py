import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from psycopg.types.json import Jsonb

from fha import linking
from fha.privacy.export import mask_sources
from fha.privacy.mask import Masker
from fha.readers import documents as doc_reader
from fha.readers import legacy, refdata, scans, se16
from fha.shipments import mismatch

PARTY_TOKEN = re.compile(r"\[PARTY_([A-Z0-9]+)\]")
CUSTOMS_EVENT = {"APR": "customs_approved", "REL": "customs_released"}


@dataclass
class Facts:
    jobs: dict = field(default_factory=dict)
    containers: dict = field(default_factory=lambda: defaultdict(list))
    charges: dict = field(default_factory=lambda: defaultdict(list))
    customs: dict = field(default_factory=lambda: defaultdict(list))
    permits: dict = field(default_factory=lambda: defaultdict(list))
    bl_to_job: dict = field(default_factory=dict)
    container_to_job: dict = field(default_factory=dict)
    permit_to_job: dict = field(default_factory=dict)
    customer: dict = field(default_factory=dict)
    voyage: dict = field(default_factory=dict)
    terminal: dict = field(default_factory=dict)


def text_hash(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _source(src) -> str:
    out = src.file
    if src.sheet:
        out += f" sheet {src.sheet}"
    if src.line:
        out += f" line {src.line}"
    if src.page:
        out += f" page {src.page}"
    return out


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_facts(exports: Path, masker: Masker) -> Facts:
    facts = Facts()
    for job in legacy.read_job_list(exports / "LEGACY_JOB_LIST.txt").rows:
        facts.jobs[job.job_no] = job
        facts.bl_to_job[job.bl_no] = job.job_no
        facts.customer[job.job_no] = masker.mask(job.customer_name, f"job list {job.job_no}").text
    for row in legacy.read_container_list(exports / "LEGACY_CONTAINER_LIST.csv").rows:
        facts.containers[row.job_no].append(row)
        facts.container_to_job[row.container_no] = row.job_no
    charges, _ = legacy.read_charges(exports / "LEGACY_CHARGES.csv")
    for row in charges.rows:
        facts.charges[row.job_no].append(row)
    for row in se16.read_table(exports / "SE16_CUSREF.txt").rows:
        facts.customs[row["JOBNO"]].append(row)
    for row in se16.read_table(exports / "SE16_PRMMST.txt").rows:
        facts.permits[row["JOBNO"]].append(row)
        if row.get("PRMNO"):
            facts.permit_to_job[row["PRMNO"]] = row["JOBNO"]
    return facts


@dataclass
class MessageLink:
    jobs: dict[str, str] = field(default_factory=dict)
    notes: list[tuple[str | None, str, str]] = field(default_factory=list)


def _vessel_mentions(text: str, vessels: set[str]) -> list[tuple[str, str]]:
    found = []
    upper = text.upper()
    for name in vessels:
        for m in re.finditer(re.escape(name) + r"(?:\s+(?:V\.?\s*)?(\d+[NSEW]))?\b", upper):
            found.append((name, m.group(1) or ""))
    return found


def _jobs_on(facts: Facts, mentions: list[tuple[str, str]], text: str = "", row: dict | None = None) -> set[str]:
    candidates = set()
    for name, voyage in mentions:
        for job_no, job in facts.jobs.items():
            if job.vessel.upper() == name and (not voyage or not facts.voyage.get(job_no) or facts.voyage[job_no] == voyage):
                candidates.add(job_no)
    if not text:
        return candidates
    parties = set(PARTY_TOKEN.findall(text))
    if row and row.get("sender_party"):
        parties |= set(PARTY_TOKEN.findall(row["sender_party"]))
    narrowed = {j for j in candidates if parties & set(PARTY_TOKEN.findall(facts.customer.get(j, "")))}
    return narrowed or candidates


def link_message(row: dict, facts: Facts, terminals: dict[str, str], as_text: str, sent: date | None) -> MessageLink:
    out = MessageLink()
    refs = row.get("references", {})
    named = [j for j in refs.get("jobs", []) if j in facts.jobs]
    unknown = [j for j in refs.get("jobs", []) if j not in facts.jobs]
    by_bl = {facts.bl_to_job[b] for b in refs.get("bls", []) if b in facts.bl_to_job}
    by_container = {facts.container_to_job[c] for c in refs.get("containers", []) if c in facts.container_to_job}
    strong = by_bl | by_container
    if strong:
        for job in strong:
            how = []
            if job in by_bl:
                how.append("B/L number")
            if job in by_container:
                how.append("container number")
            if job in named:
                how.append("job number")
            out.jobs[job] = " and ".join(how)
        for job in set(named) - strong:
            owner = ", ".join(sorted(strong))
            out.notes.append((job, "wrong reference", f"{as_text} names {job}, but its B/L or container numbers belong to {owner}. Not used as evidence for {job}."))
            for other in strong:
                out.notes.append((other, "wrong reference", f"{as_text} names {job} in the text, but its B/L or container numbers are for {other}. Linked here by those numbers."))
        return out
    text = f"{row.get('subject', '')}\n{row.get('body', '')}"
    mentions = _vessel_mentions(text, {j.vessel.upper() for j in facts.jobs.values() if j.vessel})
    if named:
        for job in named:
            own = facts.jobs[job].vessel.upper()
            if mentions and not any(name == own for name, _ in mentions):
                right = _jobs_on(facts, mentions, text, row)
                if len(right) > 1:
                    right = _jobs_on(facts, mentions)
                fits = f" It fits {', '.join(sorted(right))} instead." if 0 < len(right) <= 3 else ""
                name, voyage = mentions[0]
                out.notes.append((job, "wrong reference", f"{as_text} names {job}, but is about vessel {name} {voyage}, and {job} is on {facts.jobs[job].vessel}. Not used as evidence for {job}.{fits}"))
                if len(right) == 1:
                    found = next(iter(right))
                    out.jobs[found] = "vessel and voyage (the job number in the text is wrong)"
                    out.notes.append((found, "wrong reference", f"{as_text} names {job}, but its vessel and voyage are for {found}. Linked here by those."))
                continue
            out.jobs[job] = "job number"
        return out
    if unknown:
        out.notes.append((None, "unknown reference", f"{as_text} names {', '.join(unknown)}, which is not in the job list"))
        return out
    if mentions:
        candidates = _jobs_on(facts, mentions)
        narrowed = _jobs_on(facts, mentions, text, row)
        if len(candidates) == 1:
            out.jobs[next(iter(candidates))] = "vessel name and voyage"
        elif len(narrowed) == 1:
            out.jobs[narrowed.pop()] = "vessel name and customer"
        elif row.get("sender_kind") == "carrier" and candidates:
            for job in candidates:
                out.jobs[job] = "notice for the vessel and voyage"
        elif candidates:
            out.notes.append((None, "ambiguous reference", f"{as_text} names a vessel used by {len(candidates)} jobs and no single customer"))
        return out
    if row.get("sender_kind") == "terminal" and sent:
        lowered = text.lower()
        hit = [name for name in terminals.values() if name.split()[0].lower().rstrip("s") in lowered]
        for name in hit:
            for job_no, job in facts.jobs.items():
                if job.direction != "import" or facts.terminal.get(job_no) != name:
                    continue
                for c in facts.containers.get(job_no, []):
                    if c.discharged and c.discharged <= sent and (c.gate_out is None or c.gate_out >= sent):
                        out.jobs[job_no] = "notice for the terminal while the container was there"
                        break
    return out


def _voyages_and_terminals(facts: Facts, links: linking.Links, emails: list[dict], terminals: dict[str, str]) -> None:
    for job_no, job in facts.jobs.items():
        for doc in links.documents(job_no, "BL"):
            m = re.search(r"V\.?\s*(\d+[A-Z])", doc.vessel or "")
            if m:
                facts.voyage[job_no] = m.group(1)
                break
    found_voyage = defaultdict(Counter)
    found_terminal = defaultdict(Counter)
    for row in emails:
        refs = row.get("references", {})
        jobs = {facts.container_to_job[c] for c in refs.get("containers", []) if c in facts.container_to_job}
        jobs |= {facts.bl_to_job[b] for b in refs.get("bls", []) if b in facts.bl_to_job}
        if len(jobs) != 1:
            continue
        job_no = next(iter(jobs))
        text = f"{row.get('subject', '')}\n{row.get('body', '')}"
        for name, voyage in _vessel_mentions(text, {facts.jobs[job_no].vessel.upper()}):
            if voyage:
                found_voyage[job_no][voyage] += 1
        for name in terminals.values():
            if name in text:
                found_terminal[job_no][name] += 1
    for job_no, counts in found_voyage.items():
        facts.voyage.setdefault(job_no, counts.most_common(1)[0][0])
    for job_no, counts in found_terminal.items():
        facts.terminal[job_no] = counts.most_common(1)[0][0]


def _code_events(facts: Facts, job_no: str, docs: list) -> list[dict]:
    job = facts.jobs[job_no]
    events = []

    def add(on, kind, party, summary, source, **extra):
        events.append({"job_no": job_no, "on_date": on, "kind": kind, "party": party, "summary": summary, "source": source, "made_by": "code", **extra})

    if job.eta_etd:
        if job.direction == "import":
            add(job.eta_etd, "vessel_eta", "carrier", f"Vessel {job.vessel} due (ETA in the job list)", _source(job.source))
        else:
            add(job.eta_etd, "vessel_etd", "carrier", f"Vessel {job.vessel} due to sail (ETD in the job list)", _source(job.source))
    for c in facts.containers.get(job_no, []):
        src = _source(c.source)
        if c.discharged:
            add(c.discharged, "discharged", "terminal", f"{c.container_no} discharged from the vessel", src)
        if c.gate_out:
            text = "collected from the terminal (gate out)" if job.direction == "import" else "empty picked up from the depot (gate out)"
            add(c.gate_out, "gate_out", "haulier", f"{c.container_no} {text}", src)
        if c.gate_in:
            add(c.gate_in, "gate_in", "haulier", f"{c.container_no} full container delivered to the terminal (gate in)", src)
        if c.empty_returned:
            add(c.empty_returned, "empty_returned", "haulier", f"{c.container_no} empty returned to the depot", src)
    for i, row in enumerate(facts.customs.get(job_no, []), start=1):
        src = f"SE16_CUSREF.txt row {i} for {job_no}"
        form = row.get("FORMTYPE", "declaration")
        submitted = _date(row.get("SUBMITDT"))
        approved = _date(row.get("APPRDT"))
        status = row.get("CUSSTATUS", "")
        if submitted:
            add(submitted, "declaration_submitted", "company", f"{form} declaration submitted to Customs", src)
        if approved and status in CUSTOMS_EVENT:
            word = "released" if status == "REL" else "approved"
            add(approved, CUSTOMS_EVENT[status], "customs", f"{form} {word} by Customs (status {status})", src)
        elif status == "SUB":
            add(None, "customs_pending", "customs", f"{form} still with Customs, not approved (status SUB)", src)
    for i, row in enumerate(facts.permits.get(job_no, []), start=1):
        src = f"SE16_PRMMST.txt row {i} for {job_no}"
        kind = row.get("PRMTYPE", "permit")
        applied = _date(row.get("APPLDT"))
        approved = _date(row.get("APPRDT"))
        if applied:
            add(applied, "permit_applied", "company", f"{kind} applied for", src)
        if row.get("STATUS") == "APR" and approved:
            add(approved, "permit_approved", "agency", f"{kind} approved", src)
        elif row.get("STATUS") == "PND":
            add(None, "permit_pending", "agency", f"{kind} still pending (status PND)", src)
    for doc in docs:
        if doc.kind == "DO" and doc.issued:
            add(doc.issued, "do_released", "carrier", f"Delivery order {doc.number} issued", f"documents/{doc.file}")
    billed = defaultdict(Decimal)
    for row in facts.charges.get(job_no, []):
        if row.code in ("DEM", "DET") and row.posted:
            billed[(row.posted, row.code, row.invoice_no)] += row.amount * row.rate
    for (posted, code, invoice), amount in sorted(billed.items()):
        add(posted, "dnd_invoiced", "carrier", f"{code} billed, RM {amount.quantize(Decimal('0.01'))} on invoice {invoice}", "LEGACY_CHARGES.csv")
    return events


def _date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _masked_fields(doc, masker: Masker) -> dict:
    def m(value):
        return masker.mask(value, f"document {doc.file}").text if value else ""

    fields = {
        "bl_no": doc.bl_no,
        "invoice_ref": doc.invoice_ref,
        "vessel": doc.vessel,
        "carrier": doc.carrier,
        "containers": doc.containers,
        "packages": str(doc.packages) if doc.packages is not None else None,
        "package_unit": doc.package_unit,
        "gross_kg": str(doc.gross_kg) if doc.gross_kg is not None else None,
        "net_kg": str(doc.net_kg) if doc.net_kg is not None else None,
        "hs_codes": doc.hs_codes,
        "description": doc.description,
        "value": str(doc.value) if doc.value is not None else None,
        "currency": doc.currency,
        "status": m(doc.status),
        "parties": {role: m(p.name) for role, p in doc.parties.items()},
    }
    for key in ("port_of_loading", "port_of_discharge", "freight_terms", "incoterm", "station", "permit_type"):
        if doc.extra.get(key):
            fields[key] = m(str(doc.extra[key]))
    if doc.extra.get("haulier"):
        fields["haulier"] = m(doc.extra["haulier"])
    return fields


def _seen_masked(seen, masker: Masker) -> list[dict]:
    out = []
    for s in seen:
        value = s.value
        if s.field in ("consignee", "shipper", "buyer", "seller", "importer", "exporter"):
            value = masker.mask(value, f"document {s.file}").text
        out.append({"kind": s.kind, "file": s.file, "field": s.field, "value": value})
    return out


def _known_numbers(facts: Facts, links: linking.Links) -> scans.Known:
    known = scans.Known()
    for job_no, job in facts.jobs.items():
        known.add(job_no, "job", job_no)
    for bl, job_no in facts.bl_to_job.items():
        known.add(bl, "bl", job_no)
    for container, job_no in facts.container_to_job.items():
        known.add(container, "container", job_no)
    for permit, job_no in facts.permit_to_job.items():
        known.add(permit, "permit", job_no)
    for job_no, rows in facts.customs.items():
        for row in rows:
            known.add(row.get("FORMNO", ""), "declaration", job_no)
    kinds = {"INV": "invoice", "PL": "invoice", "DO": "do", "K1": "declaration", "K2": "declaration", "PERMIT": "permit", "BL": "bl"}
    for job_no, job_links in links.by_job.items():
        for l in job_links:
            if l.document.number and l.document.kind in kinds:
                known.add(l.document.number, kinds[l.document.kind], job_no)
    return known


def read_scans(facts: Facts, links: linking.Links, exports: Path, work_dir: Path, masker: Masker, counts: Counter) -> tuple[dict, list[tuple[str, str]]]:
    def parties(text: str) -> list[str]:
        return [s.value for s in masker.find(text) if s.kind == "PARTY"]

    on_disk = {p.stem for p in (exports / "documents").glob("*.pdf") if p.name.lower().startswith("scan_")}
    cached = scans.load_cached(work_dir / "ocr")
    counts["scans read from the OCR cache"] = len(cached)
    notes: list[tuple[str, str]] = []
    missing = len(on_disk - {Path(f.file).stem for f in cached})
    if missing:
        notes.append((f"{missing} scans have not been through OCR yet; run 'fha ocr' in the Docker image, then ingest again", "documents"))
    known = _known_numbers(facts, links)
    by_job: dict[str, list] = defaultdict(list)
    files = []
    for scan in cached:
        found, id_pages = scans.split_bundle(scan)
        counts["ID card pages left out"] += id_pages
        readable = []
        for part in found:
            if not part.kind and len(part.text.split()) < 15:
                notes.append(("scan too faint or damaged to read, check it by eye", f"documents/{part.file} page {part.page_label}"))
                counts["scan documents unreadable"] += 1
            else:
                readable.append(part)
        files.append(readable)
    for part, link in scans.link_all(files, known):
        if link.job_no is None or link.job_no not in facts.jobs:
            notes.append((link.note or "linked to a job that is not in the job list", f"documents/{part.file} page {part.page_label}"))
            counts["scan documents unlinked"] += 1
            continue
        doc = scans.read_fields(part, link, facts.jobs[link.job_no].direction, parties)
        if not part.kind:
            doc.kind = "UNKNOWN"
        by_job[link.job_no].append((doc, link))
        counts["scan documents linked"] += 1
    return by_job, notes


def _hold_notice_event(job_no: str, doc, masker: Masker) -> dict:
    reason = masker.mask(doc.extra.get("reason", ""), f"scan {doc.file}", noisy=True).text
    summary = "Shipping line notice: delivery order on hold" + (f", reason: {reason}" if reason else "")
    return {
        "job_no": job_no,
        "on_date": doc.issued,
        "kind": "do_hold_notice",
        "cause": "do_held",
        "stage": "raised",
        "party": "carrier",
        "summary": summary,
        "quote": reason,
        "source": f"documents/{doc.file} page {doc.extra['scan_pages']} (scan)",
        "made_by": "code",
    }


def ingest(conn, masker: Masker, exports: Path, year: int, work_dir: Path, company_domain: str) -> Counter:
    counts = Counter()
    mask_counts = mask_sources(masker, exports, year, work_dir / "masked", company_domain)
    counts["emails masked"] = mask_counts["emails"]
    facts = read_facts(exports, masker)
    terminals = refdata.read_terminals(exports / "REF_terminals.csv")
    docs, failed = doc_reader.read_documents(exports / "documents")
    counts["text PDFs read"] = len(docs)
    counts["text PDFs failed"] = len(failed)
    links = linking.link_documents(docs, facts.bl_to_job, facts.container_to_job, facts.permit_to_job)
    emails = _read_jsonl(work_dir / "masked" / "emails.jsonl")
    remarks = _read_jsonl(work_dir / "masked" / "tracker.jsonl")
    _voyages_and_terminals(facts, links, emails, terminals)
    scan_docs, scan_notes = read_scans(facts, links, exports, work_dir, masker, counts)

    with conn.transaction():
        for table in ("events", "data_notes", "message_links", "messages", "mismatches", "documents", "permits", "customs", "charges", "containers", "jobs"):
            conn.execute(f"delete from {table}")

        for job_no, job in facts.jobs.items():
            conn.execute(
                "insert into jobs (job_no, direction, customer, bl_no, carrier_code, vessel, voyage, terminal, eta_etd, status, source)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (job_no, job.direction, facts.customer[job_no], job.bl_no, job.bl_no[:4], job.vessel, facts.voyage.get(job_no, ""), facts.terminal.get(job_no, ""), job.eta_etd, job.status, _source(job.source)),
            )
        counts["jobs"] = len(facts.jobs)
        for job_no, rows in facts.containers.items():
            if job_no not in facts.jobs:
                counts["containers for unknown jobs"] += len(rows)
                continue
            for c in rows:
                conn.execute(
                    "insert into containers (job_no, container_no, size, type, discharged, gate_out, gate_in, empty_returned, check_digit_ok, source)"
                    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) on conflict do nothing",
                    (job_no, c.container_no, c.size, c.type, c.discharged, c.gate_out, c.gate_in, c.empty_returned, c.check_digit_ok, _source(c.source)),
                )
                counts["containers"] += 1
        for job_no, rows in facts.charges.items():
            for r in rows:
                if job_no in facts.jobs:
                    conn.execute(
                        "insert into charges (job_no, line_no, code, description, currency, amount, rate, invoice_no, posted, source) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (job_no, r.line_no, r.code, r.description, r.currency, r.amount, r.rate, r.invoice_no, r.posted, _source(r.source)),
                    )
                    counts["charge lines"] += 1
        for job_no, rows in facts.customs.items():
            for r in rows:
                if job_no in facts.jobs:
                    conn.execute(
                        "insert into customs (job_no, form_type, form_no, submitted, status, approved, hs_code, source) values (%s, %s, %s, %s, %s, %s, %s, %s)",
                        (job_no, r.get("FORMTYPE", ""), r.get("FORMNO", ""), _date(r.get("SUBMITDT")), r.get("CUSSTATUS", ""), _date(r.get("APPRDT")), r.get("HSCODE", ""), "SE16_CUSREF.txt"),
                    )
        for job_no, rows in facts.permits.items():
            for r in rows:
                if job_no in facts.jobs:
                    conn.execute(
                        "insert into permits (job_no, permit_type, permit_no, applied, approved, status, source) values (%s, %s, %s, %s, %s, %s, %s)",
                        (job_no, r.get("PRMTYPE", ""), r.get("PRMNO", ""), _date(r.get("APPLDT")), _date(r.get("APPRDT")), r.get("STATUS", ""), "SE16_PRMMST.txt"),
                    )

        for job_no in sorted(set(links.by_job) | set(scan_docs)):
            if job_no not in facts.jobs:
                continue
            job_links = links.by_job.get(job_no, [])
            job_docs = [l.document for l in job_links]
            for l in job_links:
                d = l.document
                conn.execute(
                    "insert into documents (job_no, file, pages, kind, number, issued, how_linked, fields, problems) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (job_no, d.file, str(d.pages), d.kind, d.number, d.issued, l.how, Jsonb(_masked_fields(d, masker)), Jsonb(d.problems)),
                )
                counts["documents linked"] += 1
            for d, link in scan_docs.get(job_no, []):
                fields = _masked_fields(d, masker)
                fields.update({k: d.extra[k] for k in ("scan_pages", "ocr_confidence", "ocr_method")})
                conn.execute(
                    "insert into documents (job_no, file, pages, kind, number, issued, how_linked, fields, problems, from_scan) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)",
                    (job_no, d.file, d.extra["scan_pages"], d.kind, d.number, d.issued, link.how, Jsonb(fields), Jsonb(d.problems)),
                )
                if d.kind != "UNKNOWN":
                    job_docs.append(d)
            check = mismatch.check_documents(job_docs, facts.jobs[job_no].direction)
            for mm in check.mismatches:
                conn.execute("insert into mismatches (job_no, field, seen, note, cosmetic) values (%s, %s, %s, %s, false)", (job_no, mm.field, Jsonb(_seen_masked(mm.seen, masker)), mm.note))
                counts["real mismatches"] += 1
            for mm in check.cosmetic:
                conn.execute("insert into mismatches (job_no, field, seen, note, cosmetic) values (%s, %s, %s, %s, true)", (job_no, mm.field, Jsonb(_seen_masked(mm.seen, masker)), mm.note))
            if check.missing:
                conn.execute(
                    "insert into data_notes (job_no, kind, note) values (%s, 'missing document', %s)",
                    (job_no, "no " + ", ".join(check.missing) + " found among the text PDFs or readable scans, so these were not compared"),
                )
        for note, where in scan_notes:
            conn.execute("insert into data_notes (job_no, kind, note, source) values (null, 'scan', %s, %s)", (note, where))
        for doc, reason in links.unlinked:
            conn.execute("insert into data_notes (job_no, kind, note, source) values (null, 'unlinked document', %s, %s)", (reason, f"documents/{doc.file}"))
            counts["documents unlinked"] += 1

        for row in emails:
            sent = datetime.fromisoformat(row["sent"]) if row.get("sent") else None
            source = f"email {row['file']}"
            message_id = _add_message(conn, "email", source, sent, row.get("sender_kind", ""), row.get("sender_party", ""), row.get("subject", ""), row.get("body", ""))
            result = link_message(row, facts, terminals, f"email {row['file']}", sent.date() if sent else None)
            for job_no, how in result.jobs.items():
                conn.execute("insert into message_links (message_id, job_no, how) values (%s, %s, %s) on conflict do nothing", (message_id, job_no, how))
                counts["email links"] += 1
            for job_no, kind, note in result.notes:
                conn.execute("insert into data_notes (job_no, kind, note, source) values (%s, %s, %s, %s)", (job_no, kind, note, source))
                counts[f"email notes: {kind}"] += 1
            if not result.jobs:
                counts["emails not about one shipment"] += 1

        for row in remarks:
            text = " | ".join(x for x in (row.get("status", ""), row.get("remarks", "")) if x)
            if not text.strip():
                continue
            source = f"Ops_Tracker sheet {row['sheet']} row {row['row']}"
            message_id = _add_message(conn, "remark", source, None, "internal", row.get("party", ""), "", text)
            if row["job_no"] in facts.jobs:
                conn.execute("insert into message_links (message_id, job_no, how) values (%s, %s, 'job number on the tracker row') on conflict do nothing", (message_id, row["job_no"]))
                counts["tracker remarks linked"] += 1
                job = facts.jobs[row["job_no"]]
                known = {c.container_no for c in facts.containers.get(row["job_no"], [])}
                strange = [c for c in row.get("containers", []) if c not in known]
                if row.get("bl_no") and row["bl_no"] != job.bl_no:
                    conn.execute(
                        "insert into data_notes (job_no, kind, note, source) values (%s, 'tracker conflict', %s, %s)",
                        (row["job_no"], f"the tracker row has B/L {row['bl_no']} but the job list has {job.bl_no}", source),
                    )
                if strange:
                    conn.execute(
                        "insert into data_notes (job_no, kind, note, source) values (%s, 'tracker conflict', %s, %s)",
                        (row["job_no"], f"the tracker row lists {', '.join(strange)}, which the container list does not have for this job", source),
                    )

        for job_no in facts.jobs:
            events = _code_events(facts, job_no, links.documents(job_no))
            events += [_hold_notice_event(job_no, d, masker) for d, _ in scan_docs.get(job_no, []) if d.kind == "DO_HOLD"]
            for d, _ in scan_docs.get(job_no, []):
                if d.kind == "DO" and d.issued:
                    events.append({"job_no": job_no, "on_date": d.issued, "kind": "do_released", "party": "carrier", "summary": f"Delivery order {d.number or ''} issued (read from a scan)".replace("  ", " "), "source": f"documents/{d.file} page {d.extra['scan_pages']} (scan)", "made_by": "code"})
            for e in events:
                conn.execute(
                    "insert into events (job_no, on_date, kind, cause, stage, party, summary, quote, source, made_by) values (%(job_no)s, %(on_date)s, %(kind)s, %(cause)s, %(stage)s, %(party)s, %(summary)s, %(quote)s, %(source)s, %(made_by)s)",
                    {"cause": "", "stage": "", "quote": "", **e},
                )
                counts["events from structured data"] += 1
    return counts


def _add_message(conn, kind, source, sent, sender_kind, sender_party, subject, body) -> int:
    row = conn.execute(
        "insert into messages (kind, source, sent, sender_kind, sender_party, subject, body, text_hash) values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (kind, source, sent, sender_kind, sender_party, subject, body, text_hash(subject, body)),
    ).fetchone()
    return row["id"]
