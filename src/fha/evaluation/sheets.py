import csv
import json
from pathlib import Path

from fha.privacy.mask import Masker
from fha.shipments.causes import for_direction

LABEL_COLUMNS = ["job_no", "cause", "evidence", "dd_days", "dd_amount", "mismatches", "notes"]


def test_jobs(split_file: Path) -> list[str]:
    with split_file.open(encoding="utf-8", newline="") as f:
        return [r["job_no"] for r in csv.DictReader(f) if r["split"] == "test"]


def _d(value) -> str:
    return value.strftime("%d/%m/%Y") if value else "-"


def sheet(conn, job_no: str, masker: Masker) -> str:
    job = conn.execute("select * from jobs where job_no = %s", (job_no,)).fetchone()
    codes = ", ".join(sorted(for_direction(job["direction"])))
    out = [
        f"# {job_no} ({job['direction']})",
        "",
        "Label from the facts below and the source files. The system's own conclusions are left out on purpose.",
        f"Cause codes for {job['direction']}s: {codes}. Use none if nothing held, delayed or charged it, and unclear if the evidence is missing or conflicts.",
        "",
        f"Status {job['status']}, customer {job['customer']}, carrier {job['carrier_code']}, vessel {job['vessel']} {job['voyage']}, terminal {job['terminal'] or '-'}, "
        f"{'ETA' if job['direction'] == 'import' else 'ETD'} {_d(job['eta_etd'])}, B/L {job['bl_no'] or '-'}",
        "",
        "## Containers",
    ]
    for c in conn.execute("select * from containers where job_no = %s order by container_no", (job_no,)):
        out.append(f"- {c['container_no']} {c['size']}{c['type']}: discharged {_d(c['discharged'])}, gate out {_d(c['gate_out'])}, gate in {_d(c['gate_in'])}, empty returned {_d(c['empty_returned'])}")
    out += ["", "## Charges in the legacy system"]
    for c in conn.execute("select * from charges where job_no = %s order by line_no", (job_no,)):
        out.append(f"- {c['code']} {c['description']}: {c['currency']} {c['amount']} (rate {c['rate']}), invoice {c['invoice_no']}, posted {_d(c['posted'])}")
    for table in ("customs", "permits"):
        rows = conn.execute(f"select * from {table} where job_no = %s", (job_no,)).fetchall()
        if rows:
            out += ["", f"## {table.capitalize()}"]
            for r in rows:
                out.append("- " + masker.mask(", ".join(f"{k} {v}" for k, v in r.items() if k not in ("job_no", "source") and v not in (None, "")), "eval sheet").text)
    out += ["", "## Documents"]
    for d in conn.execute("select * from documents where job_no = %s order by kind, file", (job_no,)):
        fields = {k: v for k, v in (d["fields"] or {}).items() if v not in (None, "", [], {})}
        out.append(f"- {d['kind']} {d['number'] or ''} in {d['file']}{' (scan)' if d['from_scan'] else ''}, issued {_d(d['issued'])}: {json.dumps(fields, default=str)[:600]}")
    out += ["", "## Emails and tracker remarks linked to this job (masked)"]
    rows = conn.execute(
        """select m.kind, m.source, m.sent, m.subject, m.body from messages m join message_links l on l.message_id = m.id
           where l.job_no = %s order by m.sent nulls last, m.id""",
        (job_no,),
    ).fetchall()
    for m in rows:
        out += [f"### {m['source']} ({_d(m['sent'])})", f"Subject: {m['subject']}" if m["subject"] else "", (m["body"] or "").strip()[:3000], ""]
    if not rows:
        out.append("None linked.")
    return masker.mask("\n".join(out), "eval sheet").text + "\n"


def write_sheets(conn, jobs: list[str], masker: Masker, out_dir: Path, labels: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    for job_no in jobs:
        (out_dir / f"{job_no}.md").write_text(sheet(conn, job_no, masker), encoding="utf-8")
    if not labels.exists():
        labels.parent.mkdir(parents=True, exist_ok=True)
        with labels.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(LABEL_COLUMNS)
            for job_no in jobs:
                writer.writerow([job_no] + [""] * (len(LABEL_COLUMNS) - 1))
    return len(jobs)
