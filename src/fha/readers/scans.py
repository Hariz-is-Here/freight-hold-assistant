import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from fha.readers.common import parse_date, parse_decimal
from fha.readers.documents import Document, Party
from fha.readers.ocr import OcrFile, OcrPage, classify

SURE_CONFIDENCE = 70
PACKAGE_WORDS = r"CARTONS?|CTNS|PALLETS?|PKGS|PACKAGES|BAGS|DRUMS|CASES|ROLLS|BUNDLES|CRATES|PIECES|PCS|COILS|UNITS|SACKS|BALES|REELS|SKIDS|BOXES"
CLEAN_NUMBER = re.compile(r"^\d{1,3}(?:,\d{3})*(?:\.\d+)?$|^\d+(?:\.\d+)?$")
NAME_LABELS = {
    "import": {"BL": "CONSIGNEE", "PL": "CONSIGNEE", "INV": "BUYER", "K1": "IMPORTER"},
    "export": {"BL": "SHIPPER", "INV": "SELLER", "K2": "EXPORTER"},
}
ROLE_OF_LABEL = {"CONSIGNEE": "consignee", "SHIPPER": "shipper", "BUYER": "buyer", "SELLER": "seller", "IMPORTER": "importer", "EXPORTER": "exporter"}
ID_WORDS_LONG = 11


@dataclass
class ScanDoc:
    file: str
    pages: list[int]
    kind: str
    confidence: float
    method: str
    text: str

    @property
    def page_label(self) -> str:
        return str(self.pages[0]) if len(self.pages) == 1 else f"{self.pages[0]}-{self.pages[-1]}"


@dataclass
class ScanLink:
    job_no: str | None
    how: str
    matched: dict = field(default_factory=dict)
    note: str = ""


def load_cached(cache: Path) -> list[OcrFile]:
    files = []
    for path in sorted(cache.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        pages = [OcrPage(**p) for p in data["pages"]]
        for page in pages:
            if not page.id_card:
                page.kind = classify(page.text)[0]
        files.append(OcrFile(data["file"], pages, data.get("error", "")))
    return files


def split_bundle(scan: OcrFile) -> tuple[list[ScanDoc], int]:
    docs: list[ScanDoc] = []
    id_pages = 0
    for page in scan.pages:
        if page.id_card:
            id_pages += 1
            continue
        if docs and (page.kind == docs[-1].kind or not page.kind):
            last = docs[-1]
            weight = len(last.pages)
            last.confidence = round((last.confidence * weight + page.confidence) / (weight + 1), 1)
            last.pages.append(page.page)
            last.text += "\n" + page.text
            if page.method != "plain":
                last.method = page.method
            continue
        docs.append(ScanDoc(scan.file, [page.page], page.kind, page.confidence, page.method, page.text))
    return docs, id_pages


def distance(a: str, b: str) -> int:
    if a == b:
        return 0
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def _grams(value: str) -> set[str]:
    return {value[i : i + 3] for i in range(len(value) - 2)}


def _allowed_edits(key: str) -> int:
    return 2 if len(key) >= ID_WORDS_LONG else 0


INVOICE_SHAPE = re.compile(r"(?<![A-Z0-9])([SE])\s?[I1L|]\s?[-.,]?\s?2\s?6\s?[-.,]?\s?([0-9OQ]{4})(?![0-9])")


def invoice_numbers(text: str) -> set[str]:
    upper = text.upper()
    return {f"{m.group(1)}I26{m.group(2).replace('O', '0').replace('Q', '0')}" for m in INVOICE_SHAPE.finditer(upper)}


class Known:
    def __init__(self) -> None:
        self.jobs: dict[str, set[str]] = defaultdict(set)
        self.kinds: dict[str, str] = {}
        self.grams: dict[str, set[str]] = defaultdict(set)

    def add(self, value: str, kind: str, job_no: str) -> None:
        key = re.sub(r"[^A-Z0-9]", "", (value or "").upper())
        if len(key) < 7 or len(re.sub(r"\D", "", key)) < 4:
            return
        self.jobs[key].add(job_no)
        self.kinds[key] = kind
        for gram in _grams(key):
            self.grams[gram].add(key)

    def match(self, candidate: str) -> str | None:
        pool = set()
        for gram in _grams(candidate):
            pool |= self.grams.get(gram, set())
        scored = sorted((distance(candidate, key), key) for key in pool if abs(len(key) - len(candidate)) <= 2)
        if not scored or scored[0][0] > _allowed_edits(scored[0][1]):
            return None
        best_distance, best = scored[0]
        for other_distance, other in scored[1:]:
            if other_distance <= best_distance and self.jobs[other] != self.jobs[best]:
                return None
        return best


def candidates(text: str) -> set[str]:
    out = set()
    for line in text.upper().replace("%", "X").splitlines():
        tokens = re.findall(r"[A-Z0-9]+", line)
        for i in range(len(tokens)):
            joined = ""
            for token in tokens[i : i + 4]:
                joined += token
                if len(joined) > 15:
                    break
                if len(joined) >= 7 and len(re.sub(r"\D", "", joined)) >= 4:
                    out.add(joined)
    return out | invoice_numbers(text)


def link_scan(doc: ScanDoc, known: Known) -> ScanLink:
    weights = {"job": 3, "bl": 3, "container": 2, "declaration": 2, "permit": 2, "invoice": 2, "do": 2}
    matched: dict[str, set[str]] = defaultdict(set)
    score: Counter = Counter()
    for candidate in candidates(doc.text):
        key = known.match(candidate)
        if not key or key in matched[known.kinds[key]]:
            continue
        kind = known.kinds[key]
        matched[kind].add(key)
        for job_no in known.jobs[key]:
            score[job_no] += weights.get(kind, 1)
    found = {k: sorted(v) for k, v in matched.items()}
    if not score:
        return ScanLink(None, "", found, "no known job, B/L, container or document number could be read")
    ranked = score.most_common()
    if len(ranked) > 1 and ranked[1][1] == ranked[0][1]:
        return ScanLink(None, "", found, "numbers on the scan point to more than one job: " + ", ".join(j for j, s in ranked if s == ranked[0][1]))
    job_no = ranked[0][0]
    how = "scan: " + ", ".join(f"{kind} {', '.join(keys)}" for kind, keys in found.items() if any(job_no in known.jobs[k] for k in keys))
    return ScanLink(job_no, how, found)


def link_all(files: list[list[ScanDoc]], known: Known) -> list[tuple[ScanDoc, ScanLink]]:
    links = {id(part): link_scan(part, known) for parts in files for part in parts}
    for parts in files:
        for part in parts:
            link = links[id(part)]
            if link.job_no and part.kind in ("PL", "INV"):
                for number in invoice_numbers(part.text):
                    known.add(number, "invoice", link.job_no)
    for parts in files:
        for part in parts:
            if not links[id(part)].job_no:
                links[id(part)] = link_scan(part, known)
    for parts in files:
        jobs = {links[id(p)].job_no for p in parts if links[id(p)].job_no}
        if len(jobs) != 1:
            continue
        job_no = jobs.pop()
        anchor = next(p for p in parts if links[id(p)].job_no)
        for part in parts:
            link = links[id(part)]
            if not link.job_no and "more than one job" not in link.note:
                links[id(part)] = ScanLink(job_no, f"scan: same scan file as the {anchor.kind or 'page'} on page {anchor.page_label}", link.matched)
    return [(part, links[id(part)]) for parts in files for part in parts]


def _number(text: str) -> tuple[Decimal | None, bool]:
    cleaned = re.sub(r"\s+", "", text)
    value = parse_decimal(cleaned)
    return value, bool(CLEAN_NUMBER.match(cleaned))


def _gross_kg(doc: ScanDoc) -> tuple[Decimal | None, bool]:
    upper = doc.text.upper()
    if doc.kind == "PL":
        found = re.findall(r"GROSS\s*:?\s*(\d[\d,. ]*\d)\s*KG", upper)
        return _number(found[-1]) if found else (None, False)
    for line in upper.splitlines():
        if re.search(PACKAGE_WORDS, line):
            m = re.search(r"(\d[\d,. ]*\d)\s*KGS?\b", line)
            if m:
                return _number(m.group(1))
    m = re.search(r"(\d[\d,. ]*\d)\s*KGS?\b", upper)
    return _number(m.group(1)) if m else (None, False)


def _packages(doc: ScanDoc) -> tuple[Decimal | None, str, bool]:
    upper = doc.text.upper()
    pattern = rf"TOTAL\s*[:;.]?\s*(\d[\d,]*)\s*({PACKAGE_WORDS})\b" if doc.kind == "PL" else rf"(?<![\d.,])(\d[\d,]*)\s*({PACKAGE_WORDS})\b"
    m = re.search(pattern, upper)
    if not m:
        return None, "", False
    value, clean = _number(m.group(1))
    return value, m.group(2), clean


def _party(doc: ScanDoc, label: str, find_parties) -> str:
    lines = doc.text.splitlines()
    for i, line in enumerate(lines):
        upper = line.upper()
        if label not in upper:
            continue
        on_line = sorted((w for w in ROLE_OF_LABEL if w in upper), key=upper.index)
        position = on_line.index(label)
        for following in lines[i + 1 : i + 4]:
            names = find_parties(following)
            if len(names) == len(on_line) or (len(on_line) == 1 and names):
                return names[position]
    return ""


def read_fields(doc: ScanDoc, link: ScanLink, direction: str, find_parties) -> Document:
    sure = doc.confidence >= SURE_CONFIDENCE
    out = Document(file=doc.file, kind=doc.kind, text="", pages=len(doc.pages))
    out.extra["from_scan"] = True
    out.extra["scan_pages"] = doc.page_label
    out.extra["ocr_confidence"] = doc.confidence
    out.extra["ocr_method"] = doc.method
    matched = link.matched
    if matched.get("bl"):
        out.bl_no = matched["bl"][0]
    out.containers = matched.get("container", [])
    for kind in ("declaration", "invoice", "do", "permit", "bl"):
        if matched.get(kind):
            out.number = matched[kind][0]
            break
    if doc.kind in ("BL", "PL"):
        weight, clean = _gross_kg(doc)
        if weight is not None and clean and sure:
            out.gross_kg = weight
        elif weight is not None:
            out.problems.append("gross weight on the scan could not be read clearly, so it was not compared")
        packages, unit, clean = _packages(doc)
        if packages is not None and clean and sure:
            out.packages, out.package_unit = packages, unit
        elif packages is not None:
            out.problems.append("package count on the scan could not be read clearly, so it was not compared")
    label = NAME_LABELS.get(direction, {}).get(doc.kind)
    if label:
        name = _party(doc, label, find_parties)
        if name:
            out.parties[ROLE_OF_LABEL[label]] = Party(ROLE_OF_LABEL[label], name)
    if doc.kind in ("K1", "K2"):
        m = re.search(r"STATUS\s*[:;]?\s*([A-Z /]+)", doc.text.upper())
        out.status = m.group(1).strip() if m else ""
    if doc.kind == "DO_HOLD":
        m = re.search(r"Reason\s*[:;,.]?\s*(.+)", doc.text, re.I)
        out.extra["reason"] = m.group(1).strip() if m else ""
        dates = re.findall(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b|\b\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\b", doc.text)
        out.issued = next((d for d in (parse_date(x) for x in dates) if d), None)
    if doc.kind == "DO":
        dates = re.findall(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b", doc.text)
        out.issued = next((d for d in (parse_date(x) for x in dates) if d), None)
    if not sure:
        out.problems.append(f"scan read with low confidence ({doc.confidence:.0f}%), numbers on it were not compared")
    return out
