import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from fha.readers import refdata
from fha.readers.common import normalise_container
from fha.shipments import dnd
from fha.shipments.causes import CAUSES, CONFLICTING, Cause, cite, for_direction

FREE_TIME_RE = re.compile(r"free time[^.\n]*?\bis (\d+) days", re.I)
INVOICE_RE = re.compile(r"(\d+) chargeable day.*?Total RM ([\d,]+\.\d{2})", re.I | re.S)
OPEN_STATUSES = {"HLD", "OPN", "BKD", "QRY"}


@dataclass
class Event:
    id: int
    on_date: date | None
    mentioned_date: date | None
    kind: str
    cause: str
    stage: str
    party: str
    summary: str
    quote: str
    source: str
    made_by: str
    how_linked: str = ""


@dataclass
class Finding:
    cause: Cause
    evidence: list[Event] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    start: date | None = None
    start_source: str = ""
    end: date | None = None
    end_source: str = ""
    open: bool = False
    days_caused: int = 0
    amount: Decimal = Decimal(0)
    procedure: str = ""
    payer: str = ""
    payer_source: str = ""

    @property
    def sources(self) -> int:
        return len({e.source for e in self.evidence}) + len(self.facts)


@dataclass
class Pick:
    cause: str
    explanation: str
    evidence_ids: list[str]
    confidence: str
    by: str
    model: str = ""
    problems: list[str] = field(default_factory=list)


@dataclass
class Answer:
    job: dict
    as_of: date
    containers: list[dict]
    timeline: list[Event]
    findings: list[Finding]
    charges: list[dnd.ContainerCharge]
    billed: Decimal | None
    mismatches: list[dict]
    documents: list[dict]
    notes: list[dict]
    conflicts: list[str]
    gaps: list[str]
    versions: dict[str, int]
    pick: Pick | None = None

    @property
    def chargeable_days(self) -> int:
        return sum(c.chargeable_days for c in self.charges)

    @property
    def amount(self) -> Decimal:
        return sum((c.amount for c in self.charges), Decimal(0))


@lru_cache(maxsize=4)
def _tariff(path: Path) -> tuple:
    return tuple(refdata.read_tariff(path))


@lru_cache(maxsize=4)
def current_versions(path: Path) -> dict[str, int]:
    out = {}
    for row in refdata.read_procedure_register(path):
        if row.status == "Current":
            out[row.doc_code] = row.version
    return out


def find_job(conn, reference: str) -> tuple[str | None, str]:
    ref = re.sub(r"\s+", "", reference or "").upper()
    if not ref:
        return None, "type a job, B/L or container number"
    row = conn.execute("select job_no from jobs where job_no = %s or bl_no = %s", (ref, ref)).fetchone()
    if row:
        return row["job_no"], ""
    normal = normalise_container(ref)
    if normal:
        rows = conn.execute("select distinct job_no from containers where container_no = %s", (normal[0],)).fetchall()
        if len(rows) == 1:
            return rows[0]["job_no"], ""
        if len(rows) > 1:
            return None, f"container {normal[0]} is on {len(rows)} jobs: " + ", ".join(r["job_no"] for r in rows)
    return None, f"no job, B/L or container matches {reference.strip()}"


def _events(conn, job_no: str, as_of: date) -> list[Event]:
    rows = conn.execute(
        "select e.id, e.on_date, e.mentioned_date, e.kind, e.cause, e.stage, e.party, e.summary, e.quote, e.source, e.made_by, coalesce(l.how, '') how"
        " from events e left join message_links l on l.message_id = e.message_id and l.job_no = e.job_no"
        " where e.job_no = %s and (e.on_date is null or e.on_date <= %s) order by e.on_date nulls last, e.id",
        (job_no, as_of),
    ).fetchall()
    return [Event(r["id"], r["on_date"], r["mentioned_date"], r["kind"], r["cause"], r["stage"], r["party"], r["summary"], r["quote"], r["source"], r["made_by"], r["how"]) for r in rows]


def _period_start(containers: list[dict], direction: str) -> date | None:
    key = "discharged" if direction == "import" else "gate_out"
    dates = [c[key] for c in containers if c[key]]
    return min(dates) if dates else None


def _hold_for(finding: Finding, events: list[Event], closed: bool) -> None:
    code = finding.cause.code
    raised = [e for e in finding.evidence if e.on_date and e.stage == "raised"]
    if raised and (finding.start is None or raised[0].on_date < finding.start):
        finding.start = raised[0].on_date
        finding.start_source = raised[0].source
    if finding.start is None:
        return
    if finding.end is not None:
        return
    raised_in = {e.source for e in raised}
    for e in events:
        if not e.on_date or e.on_date < finding.start:
            continue
        if e.made_by == "model" and (e.source in raised_in or (e.mentioned_date and e.mentioned_date > e.on_date)):
            continue
        if e.kind in finding.cause.ends_on or (e.cause == code and e.stage == "resolved"):
            finding.end = e.on_date
            finding.end_source = f"{e.summary} ({e.source})"
            return
    finding.open = not closed


def _permit_findings(conn, job: dict, findings: dict[str, Finding], period_start: date | None) -> None:
    code = "import_permit" if job["direction"] == "import" else "export_permit"
    for p in conn.execute("select * from permits where job_no = %s order by id", (job["job_no"],)).fetchall():
        late = p["status"] == "APR" and p["approved"] and period_start and p["approved"] > period_start
        pending = p["status"] == "PND"
        if not (late or pending or code in findings):
            continue
        finding = findings.setdefault(code, Finding(CAUSES[code]))
        if pending:
            finding.facts.append(f"{p['permit_type']} still pending in the permit table (status PND)")
        elif late:
            finding.facts.append(f"{p['permit_type']} approved on {p['approved']:%d/%m/%Y}, after the containers were already waiting from {period_start:%d/%m/%Y}")
        if p["applied"] and (finding.start is None or p["applied"] < finding.start):
            finding.start, finding.start_source = p["applied"], "SE16_PRMMST.txt (applied)"
        if p["status"] == "APR" and p["approved"]:
            finding.end, finding.end_source = p["approved"], "SE16_PRMMST.txt (approved)"


def _stated_numbers(conn, job_no: str) -> tuple[list[tuple[int, str]], list[tuple[int, Decimal, str]]]:
    free, invoices = [], []
    rows = conn.execute(
        "select m.source, m.body from messages m join message_links l on l.message_id = m.id where l.job_no = %s and m.kind = 'email'", (job_no,)
    ).fetchall()
    for r in rows:
        for m in FREE_TIME_RE.finditer(r["body"]):
            free.append((int(m.group(1)), r["source"]))
        for m in INVOICE_RE.finditer(r["body"]):
            invoices.append((int(m.group(1)), Decimal(m.group(2).replace(",", "")), r["source"]))
    return free, invoices


def build(conn, job_no: str, as_of: date, exports: Path, procedures: Path) -> Answer:
    versions = current_versions(procedures / "PROCEDURE_REGISTER.csv")
    job = conn.execute("select * from jobs where job_no = %s", (job_no,)).fetchone()
    containers = conn.execute("select * from containers where job_no = %s order by container_no", (job_no,)).fetchall()
    events = _events(conn, job_no, as_of)
    direction = job["direction"]
    period_start = _period_start(containers, direction)

    findings: dict[str, Finding] = {}
    for e in events:
        if e.cause and e.cause in for_direction(direction):
            findings.setdefault(e.cause, Finding(CAUSES[e.cause])).evidence.append(e)
    mismatches = conn.execute("select field, seen, note, cosmetic from mismatches where job_no = %s order by cosmetic, id", (job_no,)).fetchall()
    real = [m for m in mismatches if not m["cosmetic"]]
    if real and direction == "import":
        finding = findings.setdefault("document_mismatch", Finding(CAUSES["document_mismatch"]))
        for m in real:
            finding.facts.append(f"document check: {m['field']} {m['note']}")
    _permit_findings(conn, job, findings, period_start)
    closed = job["status"] == "CLS"
    for finding in findings.values():
        _hold_for(finding, events, closed)
        finding.procedure = cite(f"{finding.cause.procedure} {finding.cause.recognise}", versions)
        finding.payer = finding.cause.payer
        finding.payer_source = cite(finding.cause.payer_source, versions)

    tariff = list(_tariff(exports / "REF_carrier_free_time_and_tariff.csv"))
    tariff_doc = f"TAR-01 v{versions.get('TAR-01', 3)}"
    policy = f"POL-01 v{versions.get('POL-01', 2)}"
    holds = [
        dnd.Hold(f.cause.code, f.start, f.end, f.payer, f.payer_source, f.start_source)
        for f in findings.values()
        if f.start is not None and (f.end is not None or f.open)
    ]
    charges = []
    for c in containers:
        charge = dnd.container_charge(_Row(c), direction, job["carrier_code"], tariff, as_of, tariff_doc)
        if charge is None:
            continue
        dnd.split_by_cause(charge, holds, as_of, policy)
        charges.append(charge)
        for share in charge.shares:
            f = findings[share.cause]
            f.days_caused += share.days_caused
            f.amount += share.amount

    billed_rows = conn.execute("select sum(amount * rate) total from charges where job_no = %s and code in ('DEM', 'DET')", (job_no,)).fetchone()
    billed = billed_rows["total"].quantize(dnd.CENT) if billed_rows and billed_rows["total"] is not None else None
    documents = conn.execute("select kind, number, file, issued, how_linked, fields from documents where job_no = %s order by kind, file", (job_no,)).fetchall()
    notes = conn.execute("select kind, note, source from data_notes where job_no = %s order by kind, id", (job_no,)).fetchall()

    ranked = sorted(findings.values(), key=lambda f: (f.open, f.days_caused, f.sources, f.start or date.min), reverse=True)
    answer = Answer(dict(job), as_of, [dict(c) for c in containers], events, ranked, charges, billed, [dict(m) for m in mismatches], [dict(d) for d in documents], [dict(n) for n in notes], [], [], versions)
    _conflicts_and_gaps(conn, answer, tariff)
    return answer


class _Row:
    def __init__(self, c: dict):
        self.container_no = c["container_no"]
        self.size = c["size"]
        self.discharged = c["discharged"]
        self.gate_out = c["gate_out"]
        self.gate_in = c["gate_in"]
        self.empty_returned = c["empty_returned"]


def _conflicts_and_gaps(conn, a: Answer, tariff) -> None:
    present = {f.cause.code for f in a.findings}
    for left, right, text in CONFLICTING:
        if present & left and present & right:
            a.conflicts.append(text)
    direction = a.job["direction"]
    free_days = None
    tiers = dnd.tiers_for(tariff, a.job["carrier_code"], _period_start(a.containers, direction) or a.as_of)
    if tiers:
        free_days = tiers[0].import_free_days if direction == "import" else tiers[0].export_free_days
    stated_free, invoices = _stated_numbers(conn, a.job["job_no"])
    for days, source in stated_free:
        if free_days is not None and days != free_days:
            a.conflicts.append(f"{source} says the free time is {days} days, but the carrier tariff gives {free_days} days")
    per_container = {c.chargeable_days for c in a.charges}
    for days, total, source in invoices:
        if (days != a.chargeable_days and days not in per_container) or total != a.amount:
            a.conflicts.append(
                f"{source} (carrier invoice) says {days} chargeable days and RM {total:,.2f}; the container dates give {a.chargeable_days} days and RM {a.amount:,.2f}"
            )
    if a.billed is not None and a.billed != a.amount:
        a.conflicts.append(f"the legacy charges show RM {a.billed:,.2f} of demurrage and detention, the calculation gives RM {a.amount:,.2f}")
    if a.billed is None and a.amount > 0:
        a.gaps.append(f"RM {a.amount:,.2f} of D&D is due by the container dates, but no DEM or DET charge is in the legacy charges yet")

    held = a.job["status"] in OPEN_STATUSES
    if not a.findings and (a.chargeable_days > 0 or held):
        a.gaps.append("no reason is recorded in the emails, remarks, documents or customs and permit tables")
    for c in a.charges:
        if c.unexplained_days:
            a.gaps.append(f"{c.unexplained_days} of {c.chargeable_days} chargeable days on {c.container_no} have no dated cause, so nobody can be charged for them from the evidence")
        a.conflicts.extend(f"{c.container_no}: {n}" for n in c.notes if "overlapping" in n or "more than" in n)
    for f in a.findings:
        if f.start is None:
            a.gaps.append(f"{f.cause.label}: the evidence has no date, so its days cannot be counted")
        elif f.end is None and not f.open and a.chargeable_days:
            a.gaps.append(f"{f.cause.label}: no end date is recorded, so its days are not counted")
    customs = conn.execute("select form_type, status from customs where job_no = %s", (a.job["job_no"],)).fetchall()
    customs_causes = {"hs_query", "valuation_query", "examination", "duty_unpaid", "k2_query"}
    for c in customs:
        if c["status"] == "SUB" and not (present & customs_causes):
            a.gaps.append(f"the {c['form_type']} is still with Customs (status SUB) and no customs query, examination or duty problem is recorded")
    for n in a.notes:
        if n["kind"] == "missing document":
            a.gaps.append(n["note"])
