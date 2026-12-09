import re

from fha.llm import CloudModel
from fha.shipments.answer import Answer, Pick

PROMPT = "cause-v1"
TASK = "cause"
NOT_ENOUGH = "not_enough_evidence"
NUMBER = re.compile(r"\d[\d,./:]*\d|\d")


def _d(value) -> str:
    return value.strftime("%d/%m/%Y") if value else "no date"


def facts_text(a: Answer) -> tuple[str, dict[str, str]]:
    job = a.job
    lines = [
        f"Job {job['job_no']}, {job['direction']}, status code {job['status']}, customer {job['customer']}, as of {_d(a.as_of)}.",
        f"Vessel {job['vessel']} {job['voyage']}, {'ETA' if job['direction'] == 'import' else 'ETD'} {_d(job['eta_etd'])}.",
    ]
    for c in a.containers:
        parts = [f"{k.replace('_', ' ')} {_d(c[k])}" for k in ("discharged", "gate_out", "gate_in", "empty_returned") if c[k]]
        lines.append(f"Container {c['container_no']} {c['size']}{c['type']}: " + (", ".join(parts) or "no dates yet") + ".")
    if a.charges:
        lines.append(f"D&D worked out by the system: {a.chargeable_days} chargeable days in total, RM {a.amount:,.2f}.")
        for c in a.charges:
            lines.append(f"  {c.container_no}: {c.days_used} days used, {c.free_days} free, {c.chargeable_days} chargeable, RM {c.amount:,.2f}{', still running' if c.running else ''}.")
    ids: dict[str, str] = {}
    lines.append("")
    lines.append("Candidate causes:")
    n = 0
    for f in a.findings:
        span = f"from {_d(f.start)} to {_d(f.end) if f.end else ('still open' if f.open else 'no end found')}" if f.start else "no dates in the evidence"
        days = f", {f.days_caused} of the chargeable days fall in this hold" if f.days_caused else ""
        lines.append(f"- {f.cause.code}: {f.cause.label} ({f.procedure}), {span}{days}.")
        for e in f.evidence:
            n += 1
            ids[f"E{n}"] = f.cause.code
            lines.append(f'  E{n}: {_d(e.on_date)}, {e.source}: "{e.quote}"')
        for fact in f.facts:
            n += 1
            ids[f"E{n}"] = f.cause.code
            lines.append(f"  E{n}: system check: {fact}")
    other = [e for e in a.timeline if not e.cause and e.made_by == "model" and e.kind in ("next_sailing", "vessel_eta_changed", "customer_chasing")]
    if other:
        lines.append("")
        lines.append("Other events:")
        for e in other[:8]:
            n += 1
            ids[f"E{n}"] = ""
            lines.append(f'  E{n}: {_d(e.on_date)}, {e.source}: "{e.quote}"')
    if a.conflicts:
        lines.append("")
        lines.append("Conflicts found by the system:")
        lines.extend(f"- {c}" for c in a.conflicts)
    if a.gaps:
        lines.append("")
        lines.append("Missing evidence found by the system:")
        lines.extend(f"- {g}" for g in a.gaps)
    return "\n".join(lines), ids


def schema(codes: list[str], ids: list[str]) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["cause", "confidence", "explanation", "evidence_ids"],
        "properties": {
            "cause": {"type": "string", "enum": [*codes, NOT_ENOUGH]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "explanation": {"type": "string"},
            "evidence_ids": {"type": "array", "items": {"type": "string", "enum": ids or ["none"]}},
        },
    }


def check_pick(data: dict, text: str, ids: dict[str, str]) -> list[str]:
    problems = []
    cited = set(re.findall(r"\[(E\d+)\]", data["explanation"])) | set(data["evidence_ids"])
    unknown = sorted(i for i in cited if i not in ids)
    if unknown:
        problems.append("cites evidence that does not exist: " + ", ".join(unknown))
    if data["cause"] != NOT_ENOUGH:
        own = [i for i in cited if ids.get(i) == data["cause"]]
        if not own:
            problems.append("cites no evidence for the cause it picked")
    words = re.sub(r"\bE\d+\b", " ", data["explanation"])
    for number in NUMBER.findall(words):
        if not re.search(rf"(?<![\d.,/]){re.escape(number)}(?![\d])", text):
            problems.append(f"writes {number}, which is not in the facts")
    return problems


def rules_pick(a: Answer, why: str = "") -> Pick:
    if not a.findings:
        return Pick(NOT_ENOUGH, "No cause is recorded for this shipment in the emails, remarks, documents or the customs and permit tables.", [], "low", "rules", problems=[why] if why else [])
    top = a.findings[0]
    reason = "still open" if top.open else (f"covers {top.days_caused} of the chargeable days" if top.days_caused else f"has {top.sources} source(s)")
    text = f"{top.cause.label} ({top.procedure}) ranks first because it {reason}."
    if len(a.findings) > 1:
        text += " Other causes found: " + ", ".join(f.cause.label for f in a.findings[1:]) + "."
    if a.conflicts:
        text += " Some evidence conflicts, see below."
    return Pick(top.cause.code, text, [], "low" if a.conflicts else "medium", "rules", problems=[why] if why else [])


def pick_cause(model: CloudModel, model_name: str, a: Answer) -> Pick:
    if not a.findings:
        return rules_pick(a)
    text, ids = facts_text(a)
    codes = [f.cause.code for f in a.findings]
    reply = model.ask(TASK, model_name, PROMPT, text, schema(codes, list(ids)))
    if reply.data is None:
        return rules_pick(a, f"AI not used: {reply.error}")
    problems = check_pick(reply.data, text, ids)
    if problems:
        fallback = rules_pick(a, "AI answer failed the checks: " + "; ".join(problems))
        return fallback
    data = reply.data
    return Pick(data["cause"], data["explanation"], data["evidence_ids"], data["confidence"], "AI", reply.model)
