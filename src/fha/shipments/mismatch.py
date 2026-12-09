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


def _pick(docs: list[Document], kind: str) -> Document | None:
    found = [d for d in docs if d.kind == kind]
    return found[0] if found else None


def check_documents(docs: list[Document], direction: str) -> Check:
    result = Check()
    roles = NAME_ROLES[direction]
    names = []
    for kind, role in roles.items():
        doc = _pick(docs, kind)
        if doc and role in doc.parties and doc.parties[role].name:
            names.append(Seen(kind, doc.file, role, doc.parties[role].name))
    wanted = ["BL", "INV", "PL", "K1" if direction == "import" else "K2"]
    result.missing = [k for k in wanted if not _pick(docs, k)]
    label = "consignee name" if direction == "import" else "shipper name"
    if len(names) >= 2:
        result.compared.append(label)
        keys = {name_key(s.value) for s in names}
        exact = {s.value.strip() for s in names}
        if len(keys) > 1:
            result.mismatches.append(Mismatch(label, names, f"names differ beyond punctuation ({CITATION})"))
        elif len(exact) > 1:
            result.cosmetic.append(Mismatch(label, names, f"only punctuation or capitals differ, not a mismatch ({CITATION}.2)"))

    weights = [Seen(d.kind, d.file, "gross weight kg", str(d.gross_kg)) for d in docs if d.gross_kg]
    if len(weights) >= 2:
        result.compared.append("gross weight")
        values = [Decimal(w.value) for w in weights]
        high, low = max(values), min(values)
        if high and (high - low) / high > WEIGHT_TOLERANCE:
            pct = ((high - low) / high * 100).quantize(Decimal("0.01"))
            result.mismatches.append(Mismatch("gross weight", weights, f"differ by {pct}%, more than the 1% allowed ({CITATION}.2)"))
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
            result.mismatches.append(
                Mismatch(label, [Seen(a_kind, a.file, label, str(a.packages)), Seen(b_kind, b.file, label, str(b.packages))], f"{label} differ ({CITATION})")
            )

    bl = _pick(docs, "BL")
    decl = _pick(docs, "K1" if direction == "import" else "K2")
    if bl and decl and bl.containers and decl.containers:
        result.compared.append("containers")
        if sorted(bl.containers) != sorted(decl.containers):
            result.mismatches.append(
                Mismatch(
                    "containers",
                    [Seen("BL", bl.file, "containers", ", ".join(bl.containers)), Seen(decl.kind, decl.file, "containers", ", ".join(decl.containers))],
                    "container numbers on the B/L and the declaration differ",
                )
            )
    return result
