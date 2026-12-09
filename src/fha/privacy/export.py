import json
from collections import Counter
from pathlib import Path

from fha.privacy.mask import Masker
from fha.readers import emails as email_reader
from fha.readers import se16, tracker


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def mask_sources(masker: Masker, exports: Path, year: int, out_dir: Path) -> Counter:
    counts = Counter()

    def m(text, origin):
        result = masker.mask(text or "", origin)
        counts.update(result.counts)
        return result.text

    rows = []
    mails, failed = email_reader.read_emails(exports / "emails")
    for mail in mails:
        origin = f"email {mail.file}"
        rows.append(
            {
                "file": mail.file,
                "sent": mail.sent,
                "from": m(f"{mail.from_name} <{mail.from_address}>", origin),
                "from_domain": m(mail.from_domain, origin),
                "to": [m(f"{n} <{a}>", origin) for n, a in mail.to],
                "cc": [m(f"{n} <{a}>", origin) for n, a in mail.cc],
                "subject": m(mail.subject, origin),
                "body": m(mail.body, origin),
                "references": mail.references,
                "attachments": len(mail.attachments),
            }
        )
    _write(out_dir / "emails.jsonl", rows)
    counts["emails"] = len(rows)
    counts["emails failed"] = len(failed)

    rows = []
    for row in tracker.read_tracker(exports / "Ops_Tracker.xlsx", year).rows:
        origin = f"Ops_Tracker {row.source.sheet} row {row.source.line}"
        rows.append(
            {
                "job_no": row.job_no,
                "sheet": row.source.sheet,
                "row": row.source.line,
                "party": m(row.party, origin),
                "bl_no": row.bl_no,
                "containers": row.containers,
                "vessel_date": row.vessel_date,
                "cutoff": row.cutoff_raw,
                "status": m(row.status, origin),
                "remarks": m(row.remarks, origin),
                "handler": m(row.handler, origin),
                "contact": m(row.contact, origin),
            }
        )
    _write(out_dir / "tracker.jsonl", rows)
    counts["tracker rows"] = len(rows)

    rows = []
    for row in se16.read_table(exports / "SE16_PTYMST.txt").rows:
        rows.append(
            {
                "party_id": row["PARTYID"],
                "name": m(row.get("NAME", ""), "SE16_PTYMST"),
                "type": row.get("PTYPE", ""),
                "country": row.get("COUNTRY", ""),
                "has_id_number": bool(row.get("NRIC")),
            }
        )
    _write(out_dir / "parties.jsonl", rows)
    counts["parties"] = len(rows)
    return counts
