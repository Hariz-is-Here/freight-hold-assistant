import re
from dataclasses import dataclass, field
from decimal import Decimal

from fha.readers.documents import Document

WEIGHT_TOLERANCE = Decimal("0.01")
NAME_ROLES = {
    "import": {"BL": "consignee", "PL": "consignee", "INV": "buyer", "K1": "importer"},
    "export": {"BL": "shipper", "PL": "shipper", "INV": "seller", "K2": "exporter"},
}
CITATION = "SOP-IMP-07 v3 section 2"


@dataclass
class Seen:
    kind: str
    file: str
    field: str
    value: str


@dataclass
class Mismatch:
    field: str
    seen: list[Seen]
    note: str = ""


@dataclass
class Check:
    mismatches: list[Mismatch] = field(default_factory=list)
    cosmetic: list[Mismatch] = field(default_factory=list)
    compared: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def name_key(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", name or "")).strip().casefold()


SCAN_NOTE = "read from a scan, so check the scan before acting on it"


def _pick(docs: list[Document], kind: str) -> Document | None:
    found = sorted((d for d in docs if d.kind == kind), key=lambda d: bool(d.extra.get("from_scan")))
    return found[0] if found else None


def _label(doc: Document) -> str:
    return f"{doc.kind} scan" if doc.extra.get("from_scan") else doc.kind


def _where(doc: Document) -> str:
    return f"{doc.file} page {doc.extra['scan_pages']}" if doc.extra.get("from_scan") else doc.file


def _note(note: str, seen: list[Seen]) -> str:
    return f"{note}; {SCAN_NOTE}" if any(s.kind.endswith(" scan") for s in seen) else note


def check_documents(docs: list[Document], direction: str) -> Check:
    result = Check()
    roles = NAME_ROLES[direction]
    names = []
    for kind, role in roles.items():
        doc = _pick(docs, kind)
        if doc and role in doc.parties and doc.parties[role].name:
            names.append(Seen(_label(doc), _where(doc), role, doc.parties[role].name))
    wanted = ["BL", "INV", "PL", "K1" if direction == "import" else "K2"]
    result.missing = [k for k in wanted if not _pick(docs, k)]
    label = "consignee name" if direction == "import" else "shipper name"
    if len(names) >= 2:
        result.compared.append(label)
        keys = {name_key(s.value) for s in names}
        exact = {s.value.strip() for s in names}
        if len(keys) > 1:
            result.mismatches.append(Mismatch(label, names, _note(f"names differ beyond punctuation ({CITATION})", names)))
        elif len(exact) > 1:
            result.cosmetic.append(Mismatch(label, names, f"only punctuation or capitals differ, not a mismatch ({CITATION}.2)"))

    weights = [Seen(_label(d), _where(d), "gross weight kg", str(d.gross_kg)) for d in docs if d.gross_kg]
    if len(weights) >= 2:
        result.compared.append("gross weight")
        values = [Decimal(w.value) for w in weights]
        high, low = max(values), min(values)
        if high and (high - low) / high > WEIGHT_TOLERANCE:
            pct = ((high - low) / high * 100).quantize(Decimal("0.01"))
            result.mismatches.append(Mismatch("gross weight", weights, _note(f"differ by {pct}%, more than the 1% allowed ({CITATION}.2)", weights)))
        elif high != low:
            pct = ((high - low) / high * 100).quantize(Decimal("0.01"))
            result.cosmetic.append(Mismatch("gross weight", weights, f"differ by {pct}%, within 1%, not a mismatch ({CITATION}.2)"))

    pairs = [("BL", "PL", "packages"), ("INV", "K1" if direction == "import" else "K2", "quantity")]
    for a_kind, b_kind, label in pairs:
        a, b = _pick(docs, a_kind), _pick(docs, b_kind)
        if not a or not b or a.packages is None or b.packages is None:
            continue
        if a_kind == "BL" and a.package_unit and b.package_unit and a.package_unit.rstrip("S") != b.package_unit.rstrip("S"):
            continue
        result.compared.append(f"{label} {a_kind}/{b_kind}")
        if a.packages != b.packages:
            seen = [Seen(_label(a), _where(a), label, str(a.packages)), Seen(_label(b), _where(b), label, str(b.packages))]
            result.mismatches.append(Mismatch(label, seen, _note(f"{label} differ ({CITATION})", seen)))

    text_docs = [d for d in docs if not d.extra.get("from_scan")]
    bl = _pick(text_docs, "BL")
    decl = _pick(text_docs, "K1" if direction == "import" else "K2")
    if bl and decl and bl.containers and decl.containers:
        result.compared.append("containers")
        if sorted(bl.containers) != sorted(decl.containers):
            result.mismatches.append(
                Mismatch(
                    "containers",
                    seen := [Seen(_label(bl), _where(bl), "containers", ", ".join(bl.containers)), Seen(_label(decl), _where(decl), "containers", ", ".join(decl.containers))],
                    _note("container numbers on the B/L and the declaration differ", seen),
                )
            )
    return result
