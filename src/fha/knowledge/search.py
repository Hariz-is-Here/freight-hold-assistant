import re
import threading
from dataclasses import dataclass, field

import httpx

from fha.knowledge.build import Embedder, vector_text
from fha.llm import CloudModel

PROMPT = "kb-answer-v2"
TASK = "kb_answer"
NO_MATCH = "No matching procedure or case."
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
PERSONAL_TOKEN = re.compile(r"\[(PERSON|PHONE|EMAIL|ID_NUMBER|ACCOUNT_NO|ADDRESS|VEHICLE_NO)[_\]]")
RRF_K = 60
CANDIDATES = 20
SIMILARITY_SURE = 0.58
SIMILARITY_WITH_WORDS = 0.5
COLUMNS = "c.id, c.source, c.doc_code, c.version, c.title, c.section, c.heading, c.page, c.file, c.case_info, c.text"

QUERY_TIMEOUT, MAX_CACHED = 15, 500
_VECTORS: dict[str, list[float]] = {}
_vectors_lock = threading.Lock()


@dataclass
class Hit:
    id: int
    source: str
    doc_code: str
    version: int | None
    title: str
    section: str
    heading: str
    page: int
    file: str
    case_info: dict
    text: str
    terms: int = 0
    similarity: float | None = None
    score: float = 0.0

    @property
    def citation(self) -> str:
        if self.source == "procedure":
            return f"{self.doc_code} v{self.version} section {self.section}, page {self.page}"
        return f"closed case {self.doc_code} section {self.section}, page {self.page}"

    @property
    def link(self) -> str:
        return f"/kb/{self.file}#page={self.page}"


@dataclass
class KbAnswer:
    question: str
    text: str
    found: bool
    cited: list[Hit] = field(default_factory=list)
    procedures: list[Hit] = field(default_factory=list)
    cases: list[Hit] = field(default_factory=list)
    how: str = "search only"
    mode: str = ""


def _hit(row: dict, **extra) -> Hit:
    return Hit(**{k: row[k] for k in ("id", "source", "doc_code", "version", "title", "section", "heading", "page", "file", "case_info", "text")}, **extra)


def keyword_search(conn, question: str, source: str, limit: int = CANDIDATES) -> list[Hit]:
    words = sorted({w.lower() for w in WORD_RE.findall(question)})
    if not words:
        return []
    rows = conn.execute(
        f"""select {COLUMNS}, ts_rank_cd(c.tsv, q) as rank,
                   (select count(*) from unnest(%s::text[]) w where numnode(to_tsquery('english', w)) > 0 and c.tsv @@ to_tsquery('english', w || ':*')) as terms
            from kb_chunks c, to_tsquery('english', %s) q
            where c.current and c.source = %s and c.tsv @@ q
            order by rank desc, c.id limit %s""",
        (words, " | ".join(w + ":*" for w in words), source, limit),
    ).fetchall()
    return [_hit(r, terms=r["terms"]) for r in rows]


def vector_search(conn, vector: list[float], source: str, limit: int = CANDIDATES) -> list[Hit]:
    rows = conn.execute(
        f"""select {COLUMNS}, 1 - (c.embedding <=> %s::vector) as similarity from kb_chunks c
            where c.current and c.source = %s and c.embedding is not null
            order by c.embedding <=> %s::vector, c.id limit %s""",
        (vector_text(vector), source, vector_text(vector), limit),
    ).fetchall()
    return [_hit(r, similarity=float(r["similarity"])) for r in rows]


def question_terms(conn, question: str) -> int:
    words = sorted({w.lower() for w in WORD_RE.findall(question)})
    return conn.execute("select count(*) as n from unnest(%s::text[]) w where numnode(to_tsquery('english', w)) > 0", (words,)).fetchone()["n"]


def merge(keyword: list[Hit], vector: list[Hit]) -> list[Hit]:
    merged: dict[int, Hit] = {}
    for results in (keyword, vector):
        for rank, hit in enumerate(results, 1):
            kept = merged.setdefault(hit.id, hit)
            kept.score += 1 / (RRF_K + rank)
            kept.terms = max(kept.terms, hit.terms)
            if hit.similarity is not None:
                kept.similarity = hit.similarity
    return sorted(merged.values(), key=lambda h: (-h.score, h.id))


def relevant(hit: Hit, needed_terms: int, hybrid: bool) -> bool:
    if hybrid:
        similarity = hit.similarity or 0
        return similarity >= SIMILARITY_SURE or (similarity >= SIMILARITY_WITH_WORDS and hit.terms >= needed_terms)
    return hit.terms >= needed_terms


def query_vector(embedder: Embedder, question: str) -> list[float]:
    with _vectors_lock:
        if question in _VECTORS:
            return _VECTORS[question]
    vector = embedder([question], tries=1, timeout=QUERY_TIMEOUT)[0]
    with _vectors_lock:
        if len(_VECTORS) >= MAX_CACHED:
            _VECTORS.pop(next(iter(_VECTORS)))
        _VECTORS[question] = vector
    return vector


def search(conn, question: str, source: str, embedder: Embedder | None, limit: int, keyword_only: bool = False) -> list[Hit]:
    keyword = keyword_search(conn, question, source)
    hybrid = embedder is not None and not keyword_only
    vector = []
    if hybrid:
        try:
            vector = vector_search(conn, query_vector(embedder, question), source)
        except httpx.HTTPError:
            vector = []
    needed = min(2, question_terms(conn, question))
    return [h for h in merge(keyword, vector) if relevant(h, needed, hybrid)][:limit]


def sources_text(procedures: list[Hit], cases: list[Hit]) -> tuple[str, dict[str, Hit]]:
    ids, lines = {}, []
    for prefix, hits, label in (("P", procedures, "PROCEDURES (current rules)"), ("C", cases, "CLOSED CASES (history, not rules)")):
        if hits:
            lines.append(label)
        for n, hit in enumerate(hits, 1):
            ids[f"{prefix}{n}"] = hit
            lines.append(f"[{prefix}{n}] {hit.title}, {hit.citation}. {hit.heading}: {hit.text}")
    return "\n".join(lines), ids


def schema(ids: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["found", "answer", "sources"],
        "properties": {
            "found": {"type": "boolean"},
            "answer": {"type": "string"},
            "sources": {"type": "array", "items": {"type": "string", "enum": ids or ["none"]}},
        },
    }


def check(data: dict, ids: dict[str, Hit]) -> list[str]:
    if not data["found"]:
        return []
    problems = []
    cited = set(re.findall(r"\[([PC]\d+)\]", data["answer"])) | set(data["sources"])
    unknown = sorted(i for i in cited if i not in ids)
    if unknown:
        problems.append("cites sources that do not exist: " + ", ".join(unknown))
    if not cited & set(ids):
        problems.append("gives an answer with no source")
    if not data["answer"].strip():
        problems.append("empty answer")
    if PERSONAL_TOKEN.search(data["answer"]):
        problems.append("passes on personal details from a source")
    return problems


def answer(conn, question: str, embedder: Embedder | None, model: CloudModel | None, model_name: str, keyword_only: bool = False) -> KbAnswer:
    hybrid = embedder is not None and not keyword_only
    mode = "keyword and meaning search" if hybrid else "keyword search only (embeddings not built yet)" if not keyword_only else "keyword search only"
    procedures = search(conn, question, "procedure", embedder, 4, keyword_only)
    cases = search(conn, question, "case", embedder, 3, keyword_only)
    result = KbAnswer(question, NO_MATCH, False, procedures=procedures, cases=cases, mode=mode)
    if not procedures and not cases:
        return result
    result.found, result.cited = True, procedures + cases
    result.text = "These sections look relevant. Read them before answering."
    if model is None:
        return result
    text, ids = sources_text(procedures, cases)
    reply = model.ask(TASK, model_name, PROMPT, f"QUESTION\n{question}\n\nSOURCES\n{text}", schema(list(ids)))
    if reply.data is None:
        result.text = f"AI not used ({reply.error}). These sections look relevant. Read them before answering."
        return result
    problems = check(reply.data, ids)
    if problems:
        result.text = "AI answer failed the checks (" + "; ".join(problems) + "). These sections look relevant. Read them before answering."
        return result
    result.how = "AI"
    if not reply.data["found"]:
        result.found, result.text, result.cited = False, NO_MATCH, []
        return result
    cited = sorted(set(re.findall(r"\[([PC]\d+)\]", reply.data["answer"])) | set(reply.data["sources"]), key=lambda i: (i[0] != "P", int(i[1:])))
    result.cited = [ids[i] for i in cited]
    result.text = re.sub(r"\[([PC]\d+)\]", lambda m: f"[{ids[m.group(1)].citation}]", reply.data["answer"])
    return result
