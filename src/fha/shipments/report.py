from collections import defaultdict

from fha.shipments.answer import Answer

KIND_WORDS = {
    "discharged": "discharged",
    "gate_out": "gate out",
    "gate_in": "gate in",
    "empty_returned": "empty returned",
}


def _d(value) -> str:
    return value.strftime("%d/%m/%Y") if value else "no date"


def timeline_lines(a: Answer) -> list[str]:
    grouped = defaultdict(list)
    order = []
    for e in a.timeline:
        if e.made_by == "code" and e.kind in KIND_WORDS:
            key = (e.on_date, e.kind)
            if key not in grouped:
                order.append(("group", key))
            grouped[key].append(e)
        else:
            order.append(("event", e))
    lines = []
    for kind, item in order:
        if kind == "group":
            on, what = item
            items = grouped[item]
            names = ", ".join(e.summary.split()[0] for e in items)
            lines.append(f"{_d(on)}  {KIND_WORDS[what]}: {names}  [{items[0].source.split(' line')[0]}]")
        else:
            e = item
            cause = f" ({e.cause}, {e.stage})" if e.cause else ""
            when = f" [date in the text: {_d(e.mentioned_date)}]" if e.mentioned_date else ""
            quote = f' "{e.quote}"' if e.quote else ""
            lines.append(f"{_d(e.on_date)}  {e.summary}{cause}{when}{quote}  [{e.source}]")
    return lines


def render_text(a: Answer) -> str:
    job = a.job
    out = [
        f"{job['job_no']}  {job['direction']}  status {job['status']}  customer {job['customer']}",
        f"B/L {job['bl_no']}  vessel {job['vessel']} {job['voyage']}  terminal {job['terminal'] or 'not known'}  as of {_d(a.as_of)}",
        "",
    ]
    if a.pick:
        p = a.pick
        out.append(f"MOST LIKELY CAUSE ({p.by}{', ' + p.model if p.model else ''}, {p.confidence}): {p.cause}")
        out.append("  " + p.explanation)
        if p.problems:
            out.append("  checks: " + "; ".join(p.problems))
        out.append("")
    out.append("CAUSES FOUND")
    if not a.findings:
        out.append("  none recorded")
    for f in a.findings:
        span = f"{_d(f.start)} to {_d(f.end) if f.end else ('still open' if f.open else 'no end found')}"
        out.append(f"  {f.cause.code}: {f.cause.label}  [{f.procedure}]  {span}")
        if f.days_caused:
            out.append(f"    {f.days_caused} D&D days, RM {f.amount:,.2f}. Paid by: {f.payer} [{f.payer_source}]")
        if f.end_source:
            out.append(f"    ended by: {f.end_source}")
        for e in f.evidence:
            out.append(f'    {_d(e.on_date)} "{e.quote}" [{e.source}{", linked by " + e.how_linked if e.how_linked else ""}]')
        for fact in f.facts:
            out.append(f"    {fact}")
    out.append("")
    out.append("D&D")
    if not a.charges:
        out.append("  no container dates to count from")
    for c in a.charges:
        tiers = " + ".join(f"{t.days} x RM {t.rate}" for t in c.tiers) or "none"
        out.append(f"  {c.container_no} {c.size}: {_d(c.start)} to {_d(c.end)}{' (running)' if c.running else ''}, {c.days_used} days, {c.free_days} free, {c.chargeable_days} chargeable, {tiers} = RM {c.amount:,.2f}  [{c.citation}]")
        for s in c.shares:
            out.append(f"    {s.cause}: {s.days_caused} days of {s.hold_days} hold days, RM {s.amount:,.2f}, {s.payer}")
        if c.unexplained_days:
            out.append(f"    no recorded cause: {c.unexplained_days} days")
        for n in c.notes:
            out.append(f"    note: {n}")
    out.append(f"  total RM {a.amount:,.2f}; legacy charges RM {a.billed:,.2f}" if a.billed is not None else f"  total RM {a.amount:,.2f}; no DEM/DET in the legacy charges")
    out.append("")
    if a.mismatches:
        out.append("DOCUMENT CHECK")
        for m in a.mismatches:
            seen = "; ".join(f"{s['kind']} {s['value']} [{s['file']}]" for s in m["seen"])
            out.append(f"  {'cosmetic' if m['cosmetic'] else 'MISMATCH'} {m['field']}: {seen} ({m['note']})")
        out.append("")
    if a.conflicts:
        out.append("CONFLICTING EVIDENCE")
        out.extend(f"  {c}" for c in a.conflicts)
        out.append("")
    if a.gaps:
        out.append("MISSING EVIDENCE")
        out.extend(f"  {g}" for g in a.gaps)
        out.append("")
    other = [n for n in a.notes if n["kind"] != "missing document"]
    if other:
        out.append("DATA NOTES")
        out.extend(f"  {n['kind']}: {n['note']}" for n in other)
        out.append("")
    out.append("TIMELINE")
    out.extend("  " + line for line in timeline_lines(a))
    return "\n".join(out)
