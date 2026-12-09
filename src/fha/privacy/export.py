import json
from collections import Counter
from pathlib import Path

from fha.privacy.mask import Masker
from fha.readers import emails as email_reader
from fha import senders
from fha.readers import refdata, se16, tracker


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def _masked_rows(m, mails, tracker_rows, parties, book) -> dict[str, list[dict]]:
    emails = []
    for mail in mails:
        origin = f"email {mail.file}"
        sender = book.classify(mail.from_address)
        emails.append(
            {
                "file": mail.file,
                "sent": mail.sent,
                "from": m(f"{mail.from_name} <{mail.from_address}>", origin),
                "sender_kind": sender.kind,
                "sender_party": f"[PARTY_{sender.party_id}]" if sender.party_id else "",
                "to": [m(f"{n} <{a}>", origin) for n, a in mail.to],
                "cc": [m(f"{n} <{a}>", origin) for n, a in mail.cc],
                "subject": m(mail.subject, origin),
                "body": m(mail.body, origin),
                "references": mail.references,
                "attachments": len(mail.attachments),
            }
        )
    remarks = []
    for row in tracker_rows:
        origin = f"Ops_Tracker {row.source.sheet} row {row.source.line}"
        remarks.append(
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
    party_rows = [
        {
            "party_id": row["PARTYID"],
            "name": m(row.get("NAME", ""), "SE16_PTYMST"),
            "type": row.get("PTYPE", ""),
            "country": row.get("COUNTRY", ""),
            "has_id_number": bool(row.get("NRIC")),
        }
        for row in parties
    ]
    return {"emails": emails, "tracker": remarks, "parties": party_rows}


def mask_sources(masker: Masker, exports: Path, year: int, out_dir: Path, company_domain: str = "selatbestari.example") -> Counter:
    mails, failed = email_reader.read_emails(exports / "emails")
    tracker_rows = tracker.read_tracker(exports / "Ops_Tracker.xlsx", year).rows
    parties = se16.read_table(exports / "SE16_PTYMST.txt").rows
    carriers = {t.carrier for t in refdata.read_tariff(exports / "REF_carrier_free_time_and_tariff.csv")} if (exports / "REF_carrier_free_time_and_tariff.csv").exists() else set()
    book = senders.build(parties, company_domain, carriers)

    first = Counter()

    def learn(text, origin):
        result = masker.mask(text or "", origin)
        first.update(result.counts)
        return result.text

    _masked_rows(learn, mails, tracker_rows, parties, book)

    counts = Counter()

    def final(text, origin):
        result = masker.mask(text or "", origin)
        counts.update(result.counts)
        return result.text

    tables = _masked_rows(final, mails, tracker_rows, parties, book)
    for name, rows in tables.items():
        _write(out_dir / f"{name}.jsonl", rows)
    counts["emails"] = len(mails)
    counts["emails failed"] = len(failed)
    counts["tracker rows"] = len(tracker_rows)
    counts["parties"] = len(parties)
    counts["names found by the local model in the first pass"] = first["PERSON by local model"]
    return counts
