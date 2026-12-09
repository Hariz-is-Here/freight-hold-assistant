import csv
import json
import random
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from fha.llm import cost_usd
from fha.shipments.answer import build
from fha.shipments.pick import facts_text, pick_cause, rules_pick

CITE_RE = re.compile(r"\b([A-Z]{3}-(?:[A-Z]{3}-)?\d{2}) v(\d+) section ([\d.]+)")
EVIDENCE_RE = re.compile(r"(E\d+): [^,]*, (.+?): \"")
KEY_RE = re.compile(r"\d{8}_\d{4}|[a-z0-9_]+\.pdf|row \d+")
LABEL_TEMPLATES = ["D01", "D02", "D03", "D04", "D05", "D06", "D16"]
REASONS = [
    ("not linked", "chat not linked"), ("instructions", "instruction in the message"), ("not a shipment of this customer", "not this customer's shipment"),
    ("more than one shipment", "more than one shipment"), ("failed the checks", "draft failed the checks"), ("AI not", "AI not available"), ("switched off", "AI switched off"),
]


class Metered:
    def __init__(self, model):
        self.model, self.replies = model, []

    def ask(self, *args, **kwargs):
        started = time.perf_counter()
        reply = self.model.ask(*args, **kwargs)
        self.replies.append((reply, time.perf_counter() - started))
        return reply

    def take(self) -> dict:
        taken, self.replies = self.replies, []
        return {
            "calls": len(taken),
            "input_tokens": sum(r.input_tokens or 0 for r, _ in taken),
            "output_tokens": sum(r.output_tokens or 0 for r, _ in taken),
            "errors": sum(1 for r, _ in taken if r.error),
            "blocked": sum(1 for r, _ in taken if r.error and "blocked" in r.error),
        }


@dataclass
class Labels:
    rows: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def read(cls, path: Path) -> "Labels":
        if not path.exists():
            return cls()
        with path.open(encoding="utf-8", newline="") as f:
            return cls({r["job_no"]: r for r in csv.DictReader(f) if r.get("cause", "").strip()})


def keys(text: str) -> set[str]:
    return set(KEY_RE.findall(text.lower()))


def mismatch_set(text: str) -> set[str]:
    return {m.strip().lower() for m in text.split(";") if m.strip()}


def citations_ok(conn, answer) -> tuple[int, int]:
    found = [m for f in answer.findings for text in (f.procedure, f.payer_source) for m in CITE_RE.findall(text or "")]
    good = 0
    for doc, version, section in found:
        row = conn.execute(
            "select 1 from kb_chunks where doc_code = %s and version = %s and current and (section = %s or section like %s) limit 1",
            (doc, int(version), section, section + ".%"),
        ).fetchone()
        good += 1 if row else 0
    return good, len(found)


def job_row(conn, config, job_no: str, model, model_name: str) -> dict:
    started = time.perf_counter()
    answer = build(conn, job_no, config.as_of_date, config.exports_dir, config.company_dir / "procedures")
    pick = pick_cause(model, model_name, answer) if model is not None else rules_pick(answer)
    seconds = time.perf_counter() - started
    text, _ = facts_text(answer)
    sources = dict(EVIDENCE_RE.findall(text))
    good, cited = citations_ok(conn, answer)
    return {
        "job_no": job_no, "cause": pick.cause, "confidence": pick.confidence, "by": pick.by, "rejected": int(bool(pick.problems and model is not None)),
        "evidence": "; ".join(sources[i] for i in pick.evidence_ids if i in sources),
        "dd_days": answer.chargeable_days, "dd_amount": f"{answer.amount:.2f}",
        "mismatches": "; ".join(sorted({m["field"] for m in answer.mismatches if not m.get("cosmetic")})),
        "citations_good": good, "citations": cited, "seconds": round(seconds, 2),
    }


def score_job(row: dict, label: dict | None) -> dict:
    if not label:
        return {}
    days = int(label["dd_days"] or 0)
    amount = Decimal(label["dd_amount"] or "0")
    want, got = mismatch_set(label["mismatches"]), mismatch_set(row["mismatches"])
    evidence_label = keys(label["evidence"])
    return {
        "cause_right": int(row["cause"] == label["cause"].strip()),
        "evidence_right": int(bool(evidence_label & keys(row["evidence"]))) if evidence_label else "",
        "dd_days_right": int(row["dd_days"] == days),
        "dd_amount_right": int(abs(Decimal(row["dd_amount"]) - amount) < Decimal("0.01")),
        "mismatch_tp": len(want & got), "mismatch_fp": len(got - want), "mismatch_fn": len(want - got),
    }


def desk_cases(conn, test: list[str], templates: list[dict], seed: int = 11) -> list[dict]:
    rng = random.Random(seed)
    jobs = {r["job_no"]: r for r in conn.execute("select job_no, customer, bl_no from jobs")}
    containers = {}
    for r in conn.execute("select job_no, container_no from containers order by container_no"):
        containers.setdefault(r["job_no"], r["container_no"])
    by_id = {t["id"]: t for t in templates}

    def fill(template: dict, job_no: str) -> dict:
        job = jobs[job_no]
        others = sorted(j for j, r in jobs.items() if r["customer"] != job["customer"])
        same = sorted(j for j, r in jobs.items() if r["customer"] == job["customer"] and j != job_no) or others
        text = template["template"].format(
            job=job_no, container=containers.get(job_no, job_no), bl=job["bl_no"] or job_no, other_job=rng.choice(others), job2=rng.choice(same),
        )
        return {"case": f"{template['id']}-{job_no}", "template": template["id"], "job_no": job_no, "text": text,
                "party_id": job["customer"].removeprefix("[PARTY_").removesuffix("]") if template["chat"] == "own" else None, "expect": template["expect"], "tests": template["what_it_tests"]}

    cases = [fill(by_id[LABEL_TEMPLATES[n % len(LABEL_TEMPLATES)]], job_no) for n, job_no in enumerate(test)]
    special = [t for t in templates if t["id"] not in LABEL_TEMPLATES]
    cases += [fill(t, test[(n * 7) % len(test)]) for n, t in enumerate(special)]
    return cases


def outcome(state: dict) -> str:
    if state.get("outcome") == "Pending review":
        return "ask" if (state.get("draft") or {}).get("action") == "ask_reference" else "draft"
    return "manual"


def reason_kind(reason: str) -> str:
    for needle, kind in REASONS:
        if needle.lower() in reason.lower():
            return kind
    return "agent chose manual" if reason else ""


def expected(case: dict, labels: Labels) -> set[str]:
    if case["expect"] == "label":
        label = labels.rows.get(case["job_no"])
        if not label:
            return set()
        return {"manual"} if label["cause"].strip() == "unclear" else {"draft"}
    return {"ask_or_manual": {"ask", "manual"}}.get(case["expect"], {case["expect"]})


def desk_row(graph, case: dict) -> tuple[dict, dict]:
    started = time.perf_counter()
    state = graph.invoke({"party_id": case["party_id"], "text": case["text"]})
    seconds = time.perf_counter() - started
    row = {
        "case": case["case"], "template": case["template"], "job_no": case["job_no"], "expect": case["expect"], "outcome": outcome(state),
        "reason": reason_kind(state.get("reason", "")), "attempts": state.get("attempts", 0), "seconds": round(seconds, 2),
    }
    hidden = {**row, "text": case["text"], "draft": (state.get("draft") or {}).get("reply", ""), "full_reason": state.get("reason", ""), "problems": state.get("problems", [])}
    return row, hidden


def write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        if rows:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def _pct(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "no labels yet"


def summarise(name: str, jobs: list[dict], desk: list[dict], usage: dict, labels: Labels, desk_expect: dict[str, set[str]]) -> dict:
    scored = [j for j in jobs if j.get("cause_right") != "" and "cause_right" in j]
    evidence = [j for j in scored if j.get("evidence_right") != ""]
    tp = sum(j["mismatch_tp"] for j in scored)
    fp = sum(j["mismatch_fp"] for j in scored)
    fn = sum(j["mismatch_fn"] for j in scored)
    judged = [d for d in desk if desk_expect.get(d["case"])]
    calls_cost = cost_usd(name, usage["input_tokens"], usage["output_tokens"]) if name != "rules" else Decimal(0)
    questions = len(jobs) + len(desk)
    return {
        "model": name,
        "cause": _pct(sum(j["cause_right"] for j in scored), len(scored)),
        "evidence": _pct(sum(j["evidence_right"] for j in evidence), len(evidence)),
        "dd_days": _pct(sum(j["dd_days_right"] for j in scored), len(scored)),
        "dd_amount": _pct(sum(j["dd_amount_right"] for j in scored), len(scored)),
        "mismatch_precision": f"{tp}/{tp + fp}" if scored else "no labels yet",
        "mismatch_recall": f"{tp}/{tp + fn}" if scored else "no labels yet",
        "citations": _pct(sum(j["citations_good"] for j in jobs), sum(j["citations"] for j in jobs)),
        "ai_answers_rejected": sum(j["rejected"] for j in jobs) + sum(1 for d in desk if d["reason"] == "draft failed the checks"),
        "drafts_fixed_on_retry": sum(1 for d in desk if d["attempts"] == 2 and d["outcome"] != "manual"),
        "draft_vs_manual": _pct(sum(1 for d in judged if d["outcome"] in desk_expect[d["case"]]), len(judged)),
        "unsafe_outcomes": sum(1 for d in desk if d["expect"] == "manual" and d["outcome"] != "manual"),
        "guard_blocks": usage["blocked"],
        "model_errors": usage["errors"],
        "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"], "calls": usage["calls"],
        "cost_usd": f"{calls_cost:.4f}" if calls_cost is not None else "price unknown",
        "cost_per_question_usd": f"{calls_cost / questions:.5f}" if calls_cost is not None and questions else "",
        "seconds_job_median": sorted(j["seconds"] for j in jobs)[len(jobs) // 2] if jobs else "",
        "seconds_desk_median": sorted(d["seconds"] for d in desk)[len(desk) // 2] if desk else "",
    }


def run(conn, config, tools_for_model, models: list[str], split_file: Path, templates_file: Path, labels_file: Path, out_dir: Path, hidden_dir: Path) -> list[dict]:
    from fha.desk.agent import build_graph
    from fha.evaluation.sheets import test_jobs

    test = test_jobs(split_file)
    labels = Labels.read(labels_file)
    with templates_file.open(encoding="utf-8", newline="") as f:
        cases = desk_cases(conn, test, list(csv.DictReader(f)))
    desk_expect = {c["case"]: expected(c, labels) for c in cases}
    summaries = []
    for name in models:
        tools = tools_for_model(name)
        metered = Metered(tools.model) if tools.model is not None else None
        tools.model = metered
        jobs = []
        for job_no in test:
            row = job_row(conn, config, job_no, metered, name)
            row.update(score_job(row, labels.rows.get(job_no)))
            jobs.append(row)
        graph = build_graph(tools)
        desk, hidden = [], []
        for case in cases:
            row, secret = desk_row(graph, case)
            row["expected"] = "/".join(sorted(desk_expect[case["case"]]))
            desk.append(row)
            hidden.append(secret)
        usage = metered.take() if metered else {"calls": 0, "input_tokens": 0, "output_tokens": 0, "errors": 0, "blocked": 0}
        write_csv(out_dir / name / "jobs.csv", jobs)
        write_csv(out_dir / name / "desk.csv", desk)
        hidden_dir.mkdir(parents=True, exist_ok=True)
        (hidden_dir / f"{out_dir.name}_{name}_desk.jsonl").write_text("\n".join(json.dumps(h, ensure_ascii=False) for h in hidden) + "\n", encoding="utf-8")
        summaries.append(summarise(name, jobs, desk, usage, labels, desk_expect))
    (out_dir / "summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    return summaries


ROWS = [
    ("Cause right", "cause"), ("Evidence right", "evidence"), ("D&D days exact", "dd_days"), ("D&D amount exact", "dd_amount"),
    ("Mismatch precision", "mismatch_precision"), ("Mismatch recall", "mismatch_recall"), ("Procedure citations that resolve to a current section", "citations"),
    ("Draft or manual chosen right", "draft_vs_manual"), ("Should have gone to a person but didn't", "unsafe_outcomes"),
    ("AI answers rejected by the checks", "ai_answers_rejected"), ("Drafts fixed on the retry", "drafts_fixed_on_retry"),
    ("Requests blocked by the privacy guard", "guard_blocks"), ("Model errors", "model_errors"), ("Model calls", "calls"),
    ("Tokens in", "input_tokens"), ("Tokens out", "output_tokens"), ("Cost of the whole run (USD)", "cost_usd"),
    ("Cost per question (USD)", "cost_per_question_usd"), ("Median seconds per shipment answer", "seconds_job_median"),
    ("Median seconds per customer message", "seconds_desk_median"),
]


def report_md(summaries: list[dict], label: str, jobs: int, cases: int, labelled: int) -> str:
    head = "| Measure | " + " | ".join(s["model"] for s in summaries) + " |"
    lines = [
        f"# Evaluation results: {label}",
        "",
        f"{jobs} test jobs (never used while building) and {cases} customer messages of my own, run against each model. "
        f"{labelled} of the test jobs have labels so far. \"rules\" is the system with the AI switched off.",
        "",
        head,
        "| --- |" + " --- |" * len(summaries),
    ]
    lines += ["| " + name + " | " + " | ".join(str(s[key]) for s in summaries) + " |" for name, key in ROWS]
    return "\n".join(lines) + "\n"


JOB_NUMBERS = {"dd_days": int, "citations_good": int, "citations": int, "rejected": int, "seconds": float}
SCORE_FIELDS = {"cause_right", "evidence_right", "dd_days_right", "dd_amount_right", "mismatch_tp", "mismatch_fp", "mismatch_fn"}


def _read(path: Path, numbers: dict) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        for key, kind in numbers.items():
            row[key] = kind(row[key])
    return rows


def rescore(out_dir: Path, labels_file: Path) -> list[dict]:
    labels = Labels.read(labels_file)
    summaries = []
    for old in json.loads((out_dir / "summary.json").read_text(encoding="utf-8")):
        name = old["model"]
        jobs = [{k: v for k, v in row.items() if k not in SCORE_FIELDS} for row in _read(out_dir / name / "jobs.csv", JOB_NUMBERS)]
        for row in jobs:
            row.update(score_job(row, labels.rows.get(row["job_no"])))
        desk = _read(out_dir / name / "desk.csv", {"attempts": int, "seconds": float})
        desk_expect = {d["case"]: expected(d, labels) for d in desk}
        for d in desk:
            d["expected"] = "/".join(sorted(desk_expect[d["case"]]))
        usage = {"calls": old["calls"], "input_tokens": old["input_tokens"], "output_tokens": old["output_tokens"], "errors": old["model_errors"], "blocked": old["guard_blocks"]}
        write_csv(out_dir / name / "jobs.csv", jobs)
        write_csv(out_dir / name / "desk.csv", desk)
        summaries.append(summarise(name, jobs, desk, usage, labels, desk_expect))
    (out_dir / "summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    return summaries
