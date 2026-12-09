import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pymupdf

from fha.readers.common import BL_RE, DECLARATION_RE, INVOICE_RE, PERMIT_RE, DO_RE, Source, find_containers, parse_date, parse_decimal

TITLES = {
    "BILL OF LADING": "BL",
    "COMMERCIAL INVOICE": "INV",
    "PACKING LIST": "PL",
    "DELIVERY ORDER": "DO",
    "PERMIT APPLICATION": "PERMIT",
    "PERMIT": "PERMIT",
}
LABELS = {
    "BL": ["B/L NO.", "VESSEL / VOYAGE", "DATE OF ISSUE", "SHIPPER", "CONSIGNEE", "NOTIFY PARTY", "PORT OF LOADING", "PORT OF DISCHARGE", "CONTAINER / SEAL", "FREIGHT TERMS", "PACKAGES", "GROSS WEIGHT"],
    "INV": ["INVOICE NO.", "DATE", "INCOTERM", "SELLER", "BUYER", "Description"],
    "PL": ["INVOICE REF.", "DATE", "B/L", "CONSIGNEE", "CONTAINER(S)", "Description"],
    "K1": ["DECLARATION NO.", "STATION", "SUBMITTED", "IMPORTER", "DECLARANT (LICENSED AGENT)", "VESSEL / B/L", "CONTAINERS", "HS CODE", "DESCRIPTION", "QUANTITY", "VALUE (CIF MYR)", "EXCHANGE RATE", "DUTY / TAX MYR"],
    "K2": ["DECLARATION NO.", "STATION", "SUBMITTED", "EXPORTER", "DECLARANT (LICENSED AGENT)", "VESSEL / B/L", "CONTAINERS", "HS CODE", "DESCRIPTION", "QUANTITY", "VALUE (CIF MYR)", "EXCHANGE RATE", "DUTY / TAX MYR"],
    "PERMIT": ["PERMIT / APPLICATION NO.", "APPLICANT"],
    "DO": ["D/O NO.", "B/L", "DATE", "DELIVER TO", "CONTAINERS"],
}
WEIGHT_RE = re.compile(r"([\d.,]+)\s*(KGS?|KG|MT|TONNES?|LBS?)\b", re.I)
PACKAGES_RE = re.compile(r"([\d.,]+)\s*([A-Za-z]+)")


@dataclass
class Party:
    role: str
    name: str
    lines: list[str] = field(default_factory=list)


@dataclass
class Document:
    file: str
    kind: str
    number: str = ""
    issued: date | None = None
    carrier: str = ""
    parties: dict[str, Party] = field(default_factory=dict)
    bl_no: str = ""
    invoice_ref: str = ""
    vessel: str = ""
    containers: list[str] = field(default_factory=list)
    packages: Decimal | None = None
    package_unit: str = ""
    gross_kg: Decimal | None = None
    net_kg: Decimal | None = None
    cbm: Decimal | None = None
    hs_codes: list[str] = field(default_factory=list)
    description: str = ""
    value: Decimal | None = None
    currency: str = ""
    status: str = ""
    extra: dict = field(default_factory=dict)
    text: str = ""
    pages: int = 1
    problems: list[str] = field(default_factory=list)

    @property
    def source(self) -> Source:
        return Source(self.file, page=1)


def kind_of(path: Path, lines: list[str]) -> str | None:
    head = " ".join(lines[:2]).upper()
    if "CUSTOMS DECLARATION FORM K1" in head:
        return "K1"
    if "CUSTOMS DECLARATION FORM K2" in head:
        return "K2"
    for title, kind in TITLES.items():
        if lines and lines[0].upper().startswith(title):
            return kind
    prefix = path.name.split("_")[0].upper()
    return prefix if prefix in LABELS else None


def blocks(lines: list[str], labels: list[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    current = None
    for line in lines:
        if line in labels:
            current = line
            found.setdefault(current, [])
            continue
        if current is not None:
            found[current].append(line)
    return found


def _weight_kg(text: str) -> Decimal | None:
    m = WEIGHT_RE.search(text or "")
    if not m:
        return None
    value = parse_decimal(m.group(1))
    unit = m.group(2).upper()
    if value is None:
        return None
    if unit in ("MT", "TONNE", "TONNES"):
        return value * 1000
    if unit.startswith("LB"):
        return (value * Decimal("0.45359237")).quantize(Decimal("0.1"))
    return value


def _inline(lines: list[str], label: str) -> str:
    for line in lines:
        if line.lower().startswith(label.lower()):
            return line[len(label) :].strip(" :")
    return ""


def _first(regex: re.Pattern, text: str) -> str:
    m = regex.search(text)
    return m.group(0).upper() if m else ""


def _party(role: str, block: list[str]) -> Party | None:
    if not block:
        return None
    return Party(role, block[0], block[1:])


def parse(path: Path, text: str, pages: int = 1) -> Document | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    kind = kind_of(path, lines)
    if kind is None:
        return None
    doc = Document(file=path.name, kind=kind, text=text, pages=pages)
    b = blocks(lines, LABELS[kind])
    first = lambda label: (b.get(label) or [""])[0]
    joined = "\n".join(lines)

    if kind == "BL":
        doc.number = _first(BL_RE, first("B/L NO."))
        doc.bl_no = doc.number
        doc.carrier = re.split(r"\s+-\s+", lines[1])[0] if len(lines) > 1 else ""
        doc.vessel = first("VESSEL / VOYAGE")
        doc.issued = parse_date(first("DATE OF ISSUE"))
        for role, label in (("shipper", "SHIPPER"), ("consignee", "CONSIGNEE"), ("notify", "NOTIFY PARTY")):
            party = _party(role, b.get(label, []))
            if party:
                doc.parties[role] = party
        doc.extra["port_of_loading"] = first("PORT OF LOADING")
        doc.extra["port_of_discharge"] = first("PORT OF DISCHARGE")
        doc.extra["freight_terms"] = first("FREIGHT TERMS")
        doc.extra["container_lines"] = b.get("CONTAINER / SEAL", [])
        doc.containers = find_containers("\n".join(b.get("CONTAINER / SEAL", [])))
        m = PACKAGES_RE.search(first("PACKAGES"))
        if m:
            doc.packages, doc.package_unit = parse_decimal(m.group(1)), m.group(2).upper()
        doc.gross_kg = _weight_kg(first("GROSS WEIGHT"))
        doc.description = _inline(lines, "Description of goods")
        doc.cbm = parse_decimal(re.sub(r"[^\d.,]", "", _inline(lines, "Measurement")))
    elif kind == "INV":
        doc.number = _first(INVOICE_RE, first("INVOICE NO."))
        doc.issued = parse_date(first("DATE"))
        doc.extra["incoterm"] = first("INCOTERM")
        for role, label in (("seller", "SELLER"), ("buyer", "BUYER")):
            party = _party(role, b.get(label, []))
            if party:
                doc.parties[role] = party
        m = re.search(r"TOTAL\s*\(?([A-Z]{3})?\)?:?\s*([A-Z]{3})\s*([\d.,]+)", joined)
        if m:
            doc.currency, doc.value = m.group(2), parse_decimal(m.group(3))
        doc.extra["country_of_origin"] = _inline(lines, "Country of origin")
        rows = _item_rows(b.get("Description", []), 4)
        doc.extra["items"] = rows
        quantities = [parse_decimal(r[1]) for r in rows]
        if rows and all(q is not None for q in quantities):
            doc.packages = sum(quantities)
    elif kind == "PL":
        doc.number = _first(INVOICE_RE, first("INVOICE REF."))
        doc.invoice_ref = doc.number
        doc.issued = parse_date(first("DATE"))
        doc.bl_no = _first(BL_RE, first("B/L"))
        party = _party("consignee", b.get("CONSIGNEE", []))
        if party:
            doc.parties["consignee"] = party
        doc.parties["shipper"] = Party("shipper", lines[1] if len(lines) > 1 else "")
        doc.containers = find_containers("\n".join(b.get("CONTAINER(S)", [])))
        m = re.search(r"TOTAL:\s*([\d.,]+)\s*([A-Za-z]+)\s+Net\s+([\d.,]+)\s*kg\s+Gross\s+([\d.,]+)\s*kg(?:\s+([\d.,]+)\s*CBM)?", joined, re.I)
        if m:
            doc.packages, doc.package_unit = parse_decimal(m.group(1)), m.group(2).upper()
            doc.net_kg, doc.gross_kg = parse_decimal(m.group(3)), parse_decimal(m.group(4))
            doc.cbm = parse_decimal(m.group(5)) if m.group(5) else None
        else:
            doc.problems.append("no TOTAL line")
        doc.extra["items"] = _item_rows([l for l in b.get("Description", []) if not l.upper().startswith("TOTAL")], 4)
    elif kind in ("K1", "K2"):
        doc.number = _first(DECLARATION_RE, first("DECLARATION NO."))
        doc.issued = parse_date(first("SUBMITTED"))
        doc.extra["station"] = first("STATION")
        role = "importer" if kind == "K1" else "exporter"
        block = b.get("IMPORTER" if kind == "K1" else "EXPORTER", [])
        party = _party(role, block)
        if party:
            doc.parties[role] = party
        declarant = _party("declarant", b.get("DECLARANT (LICENSED AGENT)", []))
        if declarant:
            doc.parties["declarant"] = declarant
        vessel_bl = first("VESSEL / B/L")
        doc.bl_no = _first(BL_RE, vessel_bl)
        doc.vessel = vessel_bl.split("/")[0].strip()
        doc.containers = find_containers("\n".join(b.get("CONTAINERS", [])))
        doc.hs_codes = re.findall(r"\b\d{6,10}\b", "\n".join(b.get("HS CODE", [])))
        doc.description = first("DESCRIPTION")
        doc.packages = parse_decimal(first("QUANTITY"))
        doc.value, doc.currency = parse_decimal(first("VALUE (CIF MYR)")), "MYR"
        doc.extra["exchange_rate"] = parse_decimal(first("EXCHANGE RATE"))
        doc.extra["duty_tax_myr"] = parse_decimal(first("DUTY / TAX MYR"))
        m = re.search(r"STATUS:\s*(.+)", joined)
        doc.status = m.group(1).strip() if m else ""
    elif kind == "PERMIT":
        doc.number = _first(PERMIT_RE, first("PERMIT / APPLICATION NO."))
        doc.extra["permit_type"] = lines[1] if len(lines) > 1 else ""
        party = _party("applicant", b.get("APPLICANT", [])[:1])
        if party:
            doc.parties["applicant"] = party
        goods = _inline(lines, "Goods")
        doc.description = re.sub(r"\s*HS\s*\d+.*$", "", goods)
        doc.hs_codes = re.findall(r"\b\d{6,10}\b", goods)
        doc.status = _inline(lines, "Status").upper()
    elif kind == "DO":
        doc.number = _first(DO_RE, first("D/O NO."))
        doc.carrier = lines[1] if len(lines) > 1 else ""
        doc.bl_no = _first(BL_RE, first("B/L"))
        doc.issued = parse_date(first("DATE"))
        party = _party("deliver_to", b.get("DELIVER TO", [])[:1])
        if party:
            doc.parties["deliver_to"] = party
        doc.containers = find_containers("\n".join(b.get("CONTAINERS", [])))
        doc.extra["haulier"] = _inline(lines, "Haulier")
    if not doc.number:
        doc.problems.append("document number not found")
    return doc


def _item_rows(lines: list[str], width: int) -> list[list[str]]:
    header_skip = {"qty", "unit usd", "amount usd", "cartons", "net kg", "gross kg", "unit", "amount"}
    cells = [l for l in lines if l.lower() not in header_skip and not re.match(r"(TOTAL|Country of origin|Payment|Signed)", l, re.I)]
    rows, row = [], []
    for cell in cells:
        if not row and re.fullmatch(r"[\d.,]+", cell):
            continue
        row.append(cell)
        if len(row) == width:
            rows.append(row)
            row = []
    return rows


def read_text_pdf(path: Path) -> tuple[str, int]:
    with pymupdf.open(path) as pdf:
        return "\n".join(page.get_text("text") for page in pdf), len(pdf)


def read_documents(folder: Path) -> tuple[list[Document], list[tuple[str, str]]]:
    docs, other = [], []
    for path in sorted(folder.glob("*.pdf")):
        if path.name.lower().startswith("scan_"):
            continue
        try:
            text, pages = read_text_pdf(path)
        except Exception as exc:
            other.append((path.name, type(exc).__name__))
            continue
        doc = parse(path, text, pages)
        if doc is None:
            other.append((path.name, "unknown document type"))
        else:
            docs.append(doc)
    return docs, other
