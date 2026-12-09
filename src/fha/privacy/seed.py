import csv
import re
from collections import Counter
from pathlib import Path

from fha.privacy import patterns as p
from fha.privacy.vault import Vault, normalise
from fha.readers import emails as email_reader
from fha.readers import legacy, se16, tracker
from fha.readers.common import read_lines


def _party_index(vault: Vault) -> list[tuple[str, str]]:
    return [(normalise("PARTY", e.value), e.party_id) for e in vault.entries() if e.kind == "PARTY" and e.party_id]


def _match_party(name: str, index: list[tuple[str, str]]) -> str | None:
    key = normalise("PARTY", name)
    if not key:
        return None
    exact = {pid for n, pid in index if n == key}
    if len(exact) == 1:
        return exact.pop()
    prefix = {pid for n, pid in index if len(key) >= 8 and (n.startswith(key) or key.startswith(n))}
    return prefix.pop() if len(prefix) == 1 else None


def _add_person(vault: Vault, name: str, origin: str, party_id: str | None, vocabulary: frozenset) -> str | None:
    from fha.privacy.mask import variants

    key = normalise("PERSON", name)
    owners = set()
    for entry in vault.entries():
        if entry.kind != "PERSON":
            continue
        forms = {normalise("PERSON", v) for v in variants("PERSON", entry.value, vocabulary) if len(v.split()) > 1}
        if key in forms or normalise("PERSON", entry.value) in {normalise("PERSON", v) for v in variants("PERSON", name, vocabulary) if len(v.split()) > 1}:
            owners.add(entry.token)
    alias_of = owners.pop() if len(owners) == 1 else None
    return vault.add("PERSON", name, origin, party_id, alias_of=alias_of)


def _add_contact_text(vault: Vault, text: str, origin: str, party_id: str | None, vocabulary: frozenset, counts: Counter) -> None:
    rest = text
    for m in p.EMAIL_RE.finditer(text):
        vault.add("EMAIL", m.group(0), origin, party_id)
        counts["EMAIL"] += 1
        rest = rest.replace(m.group(0), " ")
    for regex in p.PHONE_RES:
        for m in regex.finditer(text):
            vault.add("PHONE", m.group(0), origin, party_id)
            counts["PHONE"] += 1
            rest = rest.replace(m.group(0), " ")
    name = re.sub(r"\s+", " ", re.sub(r"[|;:()\[\]]", " ", rest)).strip(" ,-/")
    if name and p.looks_like_person(name, vocabulary):
        _add_person(vault, name, origin, party_id, vocabulary)
        counts["PERSON"] += 1


def seed(vault: Vault, exports: Path, company: Path, vocabulary: frozenset, year: int) -> Counter:
    counts = Counter()
    parties = se16.read_table(exports / "SE16_PTYMST.txt")
    for row in parties.rows:
        pid = row["PARTYID"]
        origin = f"SE16_PTYMST {pid}"
        if row.get("NAME"):
            vault.add("PARTY", row["NAME"], origin, pid)
            counts["PARTY"] += 1
        if row.get("CONTACT"):
            _add_person(vault, row["CONTACT"], origin, pid, vocabulary)
            counts["PERSON"] += 1
        if row.get("ADDR"):
            vault.add("ADDRESS", row["ADDR"], origin, pid)
            counts["ADDRESS"] += 1
        if row.get("PHONE"):
            vault.add("PHONE", row["PHONE"], origin, pid)
            counts["PHONE"] += 1
        if row.get("EMAIL"):
            vault.add("EMAIL", row["EMAIL"], origin, pid)
            counts["EMAIL"] += 1

    contacts = company / "telegram_contacts.csv"
    if contacts.exists():
        lines, _ = read_lines(contacts)
        for row in csv.DictReader(lines):
            pid = (row.get("party_id") or "").strip() or None
            origin = f"telegram_contacts {pid}"
            if row.get("chat_id"):
                vault.add("CHAT", row["chat_id"], origin, pid)
                counts["CHAT"] += 1
            if row.get("company"):
                vault.add("PARTY", row["company"], origin, pid)
                counts["PARTY"] += 1
            if row.get("contact_name"):
                _add_person(vault, row["contact_name"], origin, pid, vocabulary)
                counts["PERSON"] += 1
            if row.get("phone"):
                vault.add("PHONE", row["phone"], origin, pid)
                counts["PHONE"] += 1

    index = _party_index(vault)
    for job in legacy.read_job_list(exports / "LEGACY_JOB_LIST.txt").rows:
        if job.customer_name:
            pid = _match_party(job.customer_name, index)
            vault.add("PARTY", job.customer_name, f"LEGACY_JOB_LIST {job.job_no}", pid)
            counts["PARTY matched" if pid else "PARTY unmatched"] += 1

    track = tracker.read_tracker(exports / "Ops_Tracker.xlsx", year)
    for row in track.rows:
        origin = f"Ops_Tracker {row.source.sheet} row {row.source.line}"
        if row.party:
            pid = _match_party(row.party, index)
            vault.add("PARTY", row.party, origin, pid)
            counts["PARTY matched" if pid else "PARTY unmatched"] += 1
        if row.handler:
            _add_contact_text(vault, row.handler, origin + " handler", None, vocabulary, counts)
        if row.contact:
            _add_contact_text(vault, row.contact, origin + " contact", None, vocabulary, counts)

    mails, _ = email_reader.read_emails(exports / "emails")
    for mail in mails:
        origin = f"email {mail.file}"
        for name, address in [(mail.from_name, mail.from_address), *mail.to, *mail.cc]:
            if address:
                vault.add("EMAIL", address, origin)
                counts["EMAIL header"] += 1
            if name and p.looks_like_person(name, vocabulary):
                _add_person(vault, name, origin, None, vocabulary)
                counts["PERSON header"] += 1
    return counts
