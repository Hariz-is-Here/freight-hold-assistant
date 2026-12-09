import csv
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pymupdf
from psycopg.types.json import Jsonb

from fha.privacy.mask import Masker

PAGE_BREAK = "\x0c"
SECTION_RE = re.compile(r"^(\d{1,2})\.\s+(\S.*)$")
SUB_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})\s+(\S.*)$")
HEADER_RE = re.compile(r"^Document [A-Z]+(?:-[A-Z]+)?-\d+, version \d+\.")
PAGE_RE = re.compile(r"^Page \d+ of \d+$")
CASE_KEEP = re.compile(r"^(Closed|case|Job|Direction|Carrier|Customer|Handler|Status|IMPORT|EXPORT|CC-\d{4}-\d{3}|[A-Z]{2}\d{6}|\d\d/\d\d/\d{4}|\d{4}-\d\d-\d\d)$")
EMBED_BATCH = 32


@dataclass
class Chunk:
    source: str
    doc_code: str
    version: int | None
    title: str
    section: str
    heading: str
    page: int
    file: str
    current: bool
    text: str
    case_info: dict = field(default_factory=dict)

    @property
    def embed_text(self) -> str:
        return f"{self.title}. {self.heading}. {self.text}"


class Embedder:
    CHECK_SECONDS = 60
    _checked: dict[tuple[str, str], tuple[float, bool]] = {}

    def __init__(self, url: str, model: str, timeout: float = 300):
        self.url, self.model, self.timeout = url.rstrip("/"), model, timeout

    def available(self) -> bool:
        key = (self.url, self.model)
        at, ok = Embedder._checked.get(key, (0.0, False))
        if at and time.monotonic() - at < self.CHECK_SECONDS:
            return ok
        try:
            names = [m["name"] for m in httpx.get(f"{self.url}/api/tags", timeout=10).json()["models"]]
            ok = any(n == self.model or n.startswith(self.model + ":") for n in names)
        except (httpx.HTTPError, KeyError, ValueError):
            ok = False
        Embedder._checked[key] = (time.monotonic(), ok)
        return ok

    def __call__(self, texts: list[str], tries: int = 3, timeout: float | None = None) -> list[list[float]]:
        for attempt in range(1, tries + 1):
            response = httpx.post(f"{self.url}/api/embed", json={"model": self.model, "input": texts}, timeout=timeout or self.timeout)
            if response.status_code == 200 or attempt == tries:
                response.raise_for_status()
                return response.json()["embeddings"]
            time.sleep(2 * attempt)


def vector_text(vector: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"


def is_boilerplate(line: str) -> bool:
    return bool(PAGE_RE.match(line) or HEADER_RE.match(line)) or "training exercise" in line.lower() or line.count(" | ") >= 2


def split_sections(text: str) -> list[tuple[str, str, int, str]]:
    parts, top, heading, current = [], 0, "", None
    for page, page_text in enumerate(text.split(PAGE_BREAK), 1):
        for raw in page_text.splitlines():
            line = raw.strip()
            if not line or is_boilerplate(line):
                continue
            top_match, sub_match = SECTION_RE.match(line), SUB_RE.match(line)
            if top_match and int(top_match.group(1)) == top + 1:
                top, heading = int(top_match.group(1)), top_match.group(2)
                current = [str(top), heading, page, []]
                parts.append(current)
            elif sub_match and int(sub_match.group(1)) == top:
                current = [f"{top}.{sub_match.group(2)}", heading, page, [sub_match.group(3)]]
                parts.append(current)
            elif current is not None:
                current[3].append(line)
    return [(s, h, p, " ".join(lines)) for s, h, p, lines in parts if lines]


def read_register(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [{k.strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def _pieces(raw: str, spans) -> set[str]:
    found = set()
    for span in spans:
        for piece in raw[span.start : span.end].splitlines():
            if len(piece.strip()) >= 3:
                found.add(piece.strip())
    return found


def redacted_copy(source: Path, target: Path, values: set[str], case_header: bool) -> None:
    with pymupdf.open(source) as pdf:
        for number, page in enumerate(pdf):
            for value in values:
                for rect in page.search_for(value):
                    page.add_redact_annot(rect, fill=(0, 0, 0))
            if case_header and number == 0:
                words = page.get_text("words")
                starts = [w[1] for w in words if w[4] == "1."]
                limit = min(starts) if starts else 0
                for x0, y0, x1, y1, word, *_ in words:
                    if y1 <= limit + 0.5 and not CASE_KEEP.match(word) and not word.startswith("CC-"):
                        page.add_redact_annot(pymupdf.Rect(x0, y0, x1, y1), fill=(0, 0, 0))
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
        target.parent.mkdir(parents=True, exist_ok=True)
        pdf.save(target, garbage=3, deflate=True)


@dataclass
class Source:
    source: str
    doc_code: str
    version: int | None
    title: str
    file: str
    path: Path
    current: bool
    case_info: dict = field(default_factory=dict)
    raw: str = ""


def sources(procedures: Path, cases: Path) -> list[Source]:
    found = []
    for row in read_register(procedures / "PROCEDURE_REGISTER.csv"):
        path = procedures / row["file"]
        if path.is_file():
            found.append(Source("procedure", row["doc_code"], int(row["version"]), row["title"], row["file"], path, row["status"].lower() == "current"))
    for row in read_register(cases / "CASE_INDEX.csv"):
        path = cases / row["file"]
        if path.is_file():
            info = {"closed": row["closed_date"], "direction": row.get("direction", ""), "carrier": row["carrier"], "job_no": row["job_no"]}
            title = f"Closed case {row['case_id']} ({info['direction'].lower()}, closed {row['closed_date']})"
            found.append(Source("case", row["case_id"], None, title, row["file"], path, True, info))
    return found


def build_chunks(found: list[Source], learner: Masker, final: Masker, out_dir: Path) -> list[Chunk]:
    for s in found:
        with pymupdf.open(s.path) as pdf:
            s.raw = PAGE_BREAK.join(page.get_text() for page in pdf)
        learner.mask(s.raw, f"knowledge {s.file}")
    chunks = []
    for s in found:
        masked = final.mask(s.raw, f"knowledge {s.file}").text
        redacted_copy(s.path, out_dir / s.file, _pieces(s.raw, final.find(s.raw)), s.source == "case")
        for section, heading, page, text in split_sections(masked):
            chunks.append(Chunk(s.source, s.doc_code, s.version, s.title, section, heading, page, s.file, s.current, text, s.case_info))
    return chunks


def store(conn, chunks: list[Chunk]) -> None:
    conn.execute("delete from kb_chunks")
    for c in chunks:
        conn.execute(
            "insert into kb_chunks (source, doc_code, version, title, section, heading, page, file, current, case_info, text) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (c.source, c.doc_code, c.version, c.title, c.section, c.heading, c.page, c.file, c.current, Jsonb(c.case_info), c.text),
        )


def embed_missing(conn, embedder: Embedder) -> int:
    rows = conn.execute("select id, title, heading, text from kb_chunks where embedding is null order by id").fetchall()
    for start in range(0, len(rows), EMBED_BATCH):
        batch = rows[start : start + EMBED_BATCH]
        vectors = embedder([f"{r['title']}. {r['heading']}. {r['text']}" for r in batch])
        for row, vector in zip(batch, vectors):
            conn.execute("update kb_chunks set embedding = %s::vector where id = %s", (vector_text(vector), row["id"]))
    return len(rows)
