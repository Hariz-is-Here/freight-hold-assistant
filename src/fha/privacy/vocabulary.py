from collections import defaultdict
from pathlib import Path

from fha.profiling import COMMON, EMAIL_RE, URL_RE, WORD_RE, all_texts
from fha.readers import legacy
from fha.readers.common import read_lines

MIN_FILES = 5
REFERENCE_FILES = ("REF_carrier_free_time_and_tariff.csv", "REF_terminals.csv", "REF_hs_codes_and_permits.csv")


def reference_words(exports: Path) -> set[str]:
    words = set()
    for name in REFERENCE_FILES:
        path = exports / name
        if path.exists():
            lines, _ = read_lines(path)
            words.update(w.lower() for line in lines for w in WORD_RE.findall(line))
    jobs = exports / "LEGACY_JOB_LIST.txt"
    if jobs.exists():
        for job in legacy.read_job_list(jobs).rows:
            words.update(w.lower() for w in WORD_RE.findall(job.vessel))
    return words


def build(data_dir: Path) -> frozenset[str]:
    files_per_word = defaultdict(set)
    for path, text in all_texts(data_dir):
        if path.name.startswith("scan_"):
            continue
        text = EMAIL_RE.sub(" ", URL_RE.sub(" ", text))
        for word in WORD_RE.findall(text):
            if word.islower() and len(word) >= 2:
                files_per_word[word].add(path)
    common = {w for w, files in files_per_word.items() if len(files) >= MIN_FILES}
    return frozenset(common | reference_words(data_dir / "exports") | COMMON)


def load_or_build(data_dir: Path, work_dir: Path) -> frozenset[str]:
    path = work_dir / "vocabulary.txt"
    if path.exists():
        return frozenset(path.read_text(encoding="utf-8").split())
    words = build(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(sorted(words)), encoding="utf-8")
    return words
