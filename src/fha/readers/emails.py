from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from fha.readers.common import Source, find_references

MAX_EMAIL_BYTES = 2_000_000


@dataclass
class Email:
    file: str
    message_id: str
    sent: datetime | None
    from_name: str
    from_address: str
    to: list[tuple[str, str]]
    cc: list[tuple[str, str]]
    subject: str
    body: str
    references: dict = field(default_factory=dict)
    attachments: list[str] = field(default_factory=list)

    @property
    def source(self) -> Source:
        return Source(self.file)

    @property
    def from_domain(self) -> str:
        return self.from_address.rsplit("@", 1)[-1].lower() if "@" in self.from_address else ""


def read_email(path: Path) -> Email:
    if path.stat().st_size > MAX_EMAIL_BYTES:
        raise ValueError("email too large")
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    body_part = message.get_body(preferencelist=("plain",))
    body = body_part.get_content() if body_part is not None else ""
    attachments = [part.get_filename() or "unnamed" for part in message.iter_attachments()]
    sender = getaddresses([str(message.get("From", ""))])
    from_name, from_address = sender[0] if sender else ("", "")
    try:
        sent = parsedate_to_datetime(str(message.get("Date"))) if message.get("Date") else None
    except (TypeError, ValueError):
        sent = None
    subject = str(message.get("Subject", ""))
    return Email(
        file=path.name,
        message_id=str(message.get("Message-ID", path.name)).strip("<>"),
        sent=sent,
        from_name=from_name,
        from_address=from_address.lower(),
        to=getaddresses([str(v) for v in message.get_all("To", [])]),
        cc=getaddresses([str(v) for v in message.get_all("Cc", [])]),
        subject=subject,
        body=body.strip(),
        references=find_references(subject + "\n" + body),
        attachments=attachments,
    )


def read_emails(folder: Path) -> tuple[list[Email], list[tuple[str, str]]]:
    emails, failed = [], []
    for path in sorted(folder.glob("*.eml")):
        try:
            emails.append(read_email(path))
        except Exception as exc:
            failed.append((path.name, type(exc).__name__))
    return emails, failed
