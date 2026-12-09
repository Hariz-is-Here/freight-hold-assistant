import json
import random
import re
from pathlib import Path

from fha.privacy.vault import TOKEN_RE
from fha.readers import legacy
from fha.readers.common import CONTAINER_RE, JOB_RE, BL_RE

PIECE = re.compile(r"\[[A-Z_]+(?:_[A-Z0-9]+)?\]|[A-Za-zÀ-ɏ]+|\d+(?:[.,:/-]\d+)*|\s+|.", re.S)
LONG_DIGITS = re.compile(r"\d(?:[\s-]?\d){6,}")


def veil(text: str, vocabulary: frozenset[str]) -> str:
    if not text:
        return ""
    text = str(text)
    keep = []
    for m in list(CONTAINER_RE.finditer(text)) + list(JOB_RE.finditer(text)) + list(BL_RE.finditer(text)):
        keep.append((m.start(), m.end()))

    def kept(pos: int) -> bool:
        return any(a <= pos < b for a, b in keep)

    out = []
    pos = 0
    for piece in PIECE.findall(text):
        start = pos
        pos += len(piece)
        if kept(start) or piece.isspace() or TOKEN_RE.fullmatch(piece) or re.fullmatch(r"\[[A-Z_]+\]", piece):
            out.append(piece)
        elif piece[0].isdigit():
            out.append(re.sub(r"\d", "9", piece) if LONG_DIGITS.search(piece) else piece)
        elif piece[0].isalpha():
            low = piece.lower()
            if low in vocabulary or (piece.isupper() and len(piece) <= 3):
                out.append(piece)
            else:
                out.append("".join("A" if ch.isupper() else "a" for ch in piece))
        else:
            out.append(piece)
    return "".join(out)


def test_references(project_dir: Path, exports: Path) -> set[str]:
    split = project_dir / "eval" / "split.csv"
    if not split.exists():
        return set()
    test_jobs = {line.split(",")[0] for line in split.read_text(encoding="utf-8").splitlines()[1:] if ",test," in line}
    refs = set(test_jobs)
    for job in legacy.read_job_list(exports / "LEGACY_JOB_LIST.txt").rows:
        if job.job_no in test_jobs:
            refs.add(job.bl_no)
    for row in legacy.read_container_list(exports / "LEGACY_CONTAINER_LIST.csv").rows:
        if row.job_no in test_jobs:
            refs.add(row.container_no)
    return refs


def peek(masked_dir: Path, what: str, count: int, vocabulary: frozenset[str], hidden: set[str], seed: int = 1) -> list[str]:
    path = masked_dir / f"{what}.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if what == "emails":
        rows = [r for r in rows if not (set(sum(r["references"].values(), [])) & hidden)]
    elif what == "tracker":
        rows = [r for r in rows if r["job_no"] not in hidden]
    rng = random.Random(seed)
    sample = rng.sample(rows, min(count, len(rows)))
    out = [f"{len(rows)} {what} rows after leaving out test jobs, showing {len(sample)}", ""]
    for row in sample:
        if what == "emails":
            out.append(f"--- {row['file']} | {row['sent']} | from {veil(row['from'], vocabulary)} ({row['sender_kind']} {row['sender_party']})")
            out.append("subject: " + veil(row["subject"], vocabulary))
            out.append(veil(row["body"], vocabulary))
        else:
            out.append(" | ".join(f"{k}={veil(str(v), vocabulary)}" for k, v in row.items()))
        out.append("")
    return out
