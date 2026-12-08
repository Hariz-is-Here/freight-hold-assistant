import csv
import random
from collections import defaultdict
from pathlib import Path

from fha.readers import legacy
from fha.settings import Settings

SEED = 20261120
TEST_SHARE = 0.3


def stratum(job, dd_jobs: set[str]) -> str:
    state = "closed" if job.status == "CLS" else "open"
    dd = "dd" if job.job_no in dd_jobs else "no_dd"
    return f"{job.direction}/{state}/{dd}"


def make_split(config: Settings) -> list[dict]:
    jobs = legacy.read_job_list(config.exports_dir / "LEGACY_JOB_LIST.txt").rows
    charges, _ = legacy.read_charges(config.exports_dir / "LEGACY_CHARGES.csv")
    dd_jobs = {c.job_no for c in charges.rows if c.code in ("DEM", "DET")}
    groups = defaultdict(list)
    for job in sorted(jobs, key=lambda j: j.job_no):
        groups[stratum(job, dd_jobs)].append(job.job_no)
    rng = random.Random(SEED)
    rows = []
    for name in sorted(groups):
        members = groups[name][:]
        rng.shuffle(members)
        n_test = round(len(members) * TEST_SHARE)
        for i, job_no in enumerate(members):
            rows.append({"job_no": job_no, "split": "test" if i < n_test else "build", "stratum": name})
    return sorted(rows, key=lambda r: r["job_no"])


def write_split(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["job_no", "split", "stratum"])
        writer.writeheader()
        writer.writerows(rows)


def read_split(path: Path) -> dict[str, str]:
    with path.open(encoding="utf-8") as f:
        return {row["job_no"]: row["split"] for row in csv.DictReader(f)}
