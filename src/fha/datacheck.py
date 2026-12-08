from collections import Counter, defaultdict
from decimal import Decimal

from fha.readers import emails as email_reader
from fha.readers import legacy, refdata, se16, tracker
from fha.settings import Settings


def _counts(counter: Counter) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0]))))


def check(config: Settings) -> list[str]:
    exports, company = config.exports_dir, config.company_dir
    out = []

    jobs = legacy.read_job_list(exports / "LEGACY_JOB_LIST.txt")
    job_nos = {j.job_no for j in jobs.rows}
    out.append(f"Job list: {len(jobs.rows)} jobs, {len(job_nos)} distinct")
    out.append("  by direction and status: " + _counts(Counter((j.direction, j.status) for j in jobs.rows)))
    out.append("  set aside: " + _counts(Counter(s.reason for s in jobs.set_aside)))
    out.append(f"  jobs with no ETA/ETD date: {sum(j.eta_etd is None for j in jobs.rows)}")

    containers = legacy.read_container_list(exports / "LEGACY_CONTAINER_LIST.csv")
    out.append(f"Container list: {len(containers.rows)} rows, {len({c.container_no for c in containers.rows})} distinct containers")
    out.append("  set aside: " + _counts(Counter(s.reason for s in containers.set_aside)))
    out.append(f"  failed ISO 6346 check digit: {sum(not c.check_digit_ok for c in containers.rows)}")
    out.append(f"  rows for jobs not in job list: {sum(c.job_no not in job_nos for c in containers.rows)}")
    per_job = Counter(c.job_no for c in containers.rows)
    out.append(f"  jobs with containers: {len(per_job)}, containers per job: {_counts(Counter(per_job.values()))}")
    for name in ("discharged", "gate_out", "gate_in", "empty_returned"):
        out.append(f"  {name} filled: {sum(getattr(c, name) is not None for c in containers.rows)}")
    dup = Counter(c.container_no for c in containers.rows)
    out.append(f"  containers on more than one row: {sum(1 for v in dup.values() if v > 1)}")

    charges, totals = legacy.read_charges(exports / "LEGACY_CHARGES.csv")
    out.append(f"Charges: {len(charges.rows)} lines, {len(totals)} job totals")
    out.append("  codes: " + _counts(Counter(c.code for c in charges.rows)))
    out.append("  currencies: " + _counts(Counter(c.currency for c in charges.rows)))
    out.append(f"  negative amounts: {sum(c.amount < 0 for c in charges.rows)}")
    by_job_myr = defaultdict(Decimal)
    for c in charges.rows:
        by_job_myr[c.job_no] += c.amount * c.rate
    match_myr = sum(1 for t in totals if by_job_myr[t.job_no].quantize(Decimal("0.01")) == t.amount)
    out.append(f"  totals equal to the MYR sum rounded once: {match_myr} of {len(totals)}")
    out.append(f"  jobs with no total line: {len(job_nos - {t.job_no for t in totals})}")
    out.append(f"  charge lines for jobs not in job list: {sum(c.job_no not in job_nos for c in charges.rows)}")
    out.append(f"  jobs with D&D lines (DEM or DET): {len({c.job_no for c in charges.rows if c.code in ('DEM', 'DET')})}")

    for table in ("SE16_CUSREF.txt", "SE16_PRMMST.txt", "SE16_PTYMST.txt"):
        result = se16.read_table(exports / table)
        out.append(f"{table}: {len(result.rows)} rows, set aside: " + _counts(Counter(s.reason for s in result.set_aside)))
        if table == "SE16_CUSREF.txt":
            out.append("  form type and status: " + _counts(Counter((r["FORMTYPE"], r["CUSSTATUS"]) for r in result.rows)))
            out.append(f"  jobs not in job list: {sum(r['JOBNO'] not in job_nos for r in result.rows)}")
        if table == "SE16_PRMMST.txt":
            out.append("  status: " + _counts(Counter(r["STATUS"] for r in result.rows)))
        if table == "SE16_PTYMST.txt":
            out.append("  party type: " + _counts(Counter(r["PTYPE"] for r in result.rows)))
            out.append(f"  parties with an NRIC: {sum(bool(r['NRIC']) for r in result.rows)}")

    track = tracker.read_tracker(exports / "Ops_Tracker.xlsx", config.as_of_date.year)
    out.append(f"Ops tracker: {len(track.rows)} rows")
    out.append("  by sheet: " + _counts(Counter(r.source.sheet for r in track.rows)))
    out.append("  set aside: " + _counts(Counter(s.reason for s in track.set_aside)))
    out.append(f"  rows with no readable date: {sum(r.vessel_date is None for r in track.rows)}")
    out.append(f"  rows for jobs not in job list: {sum(r.job_no not in job_nos for r in track.rows)}")
    out.append(f"  rows with remarks: {sum(bool(r.remarks) for r in track.rows)}")
    out.append(f"  jobs on more than one row: {sum(1 for v in Counter(r.job_no for r in track.rows).values() if v > 1)}")

    mails, failed = email_reader.read_emails(exports / "emails")
    out.append(f"Emails: {len(mails)} read, {len(failed)} failed, with attachments: {sum(bool(m.attachments) for m in mails)}")
    linked = Counter()
    for m in mails:
        kinds = [k for k, v in m.references.items() if v]
        linked["any reference" if kinds else "no reference"] += 1
        for k in kinds:
            linked[k] += 1
    out.append("  references: " + _counts(linked))
    out.append(f"  emails naming a job not in the job list: {sum(any(j not in job_nos for j in m.references['jobs']) for m in mails)}")
    out.append(f"  distinct sender domains: {len({m.from_domain for m in mails})}")

    tiers = refdata.read_tariff(exports / "REF_carrier_free_time_and_tariff.csv")
    out.append(f"Tariff: {len(tiers)} tiers for {len({t.carrier_code for t in tiers})} carriers")
    procedures = refdata.read_procedure_register(company / "procedures" / "PROCEDURE_REGISTER.csv")
    out.append("Procedures: " + _counts(Counter(p.status for p in procedures)))
    missing = [p.file for p in procedures if not (company / "procedures" / p.file).exists()]
    out.append(f"  files listed but missing: {len(missing)}")
    cases = refdata.read_case_index(company / "closed_cases" / "CASE_INDEX.csv")
    out.append(f"Closed cases: {len(cases)}, files missing: {sum(not (company / 'closed_cases' / c.file).exists() for c in cases)}")
    out.append(f"  cases about jobs in the current job list: {sum(c.job_no in job_nos for c in cases)}")
    return out
