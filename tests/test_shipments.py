from datetime import date, datetime
from decimal import Decimal

from fha.ingest import Facts, link_message
from fha.readers.common import Source
from fha.readers.legacy import ContainerRow, JobRow
from fha.readers.refdata import TariffTier
from fha.shipments import dnd
from fha.shipments.answer import Answer, Event, Finding, _hold_for
from fha.shipments.causes import CAUSES
from fha.shipments.pick import NOT_ENOUGH, check_pick, rules_pick
from fha.shipments.text_events import Message, check_events

SRC = Source("test")


def facts() -> Facts:
    f = Facts()
    for job_no, vessel, bl, box in (("IM269001", "DEMO STAR", "DEMO26000001", "DEMU1000001"), ("IM269002", "TEST WAVE", "DEMO26000002", "DEMU1000002")):
        f.jobs[job_no] = JobRow(job_no, "import", "Kenari Ujian Sdn Bhd", bl, vessel, date(2026, 6, 1), "CLS", SRC)
        f.bl_to_job[bl] = job_no
        f.container_to_job[box] = job_no
        f.containers[job_no].append(ContainerRow(job_no, box, box, True, "40", "GP", "", date(2026, 6, 1), None, None, None, SRC))
        f.customer[job_no] = "[PARTY_K0001]"
    f.voyage = {"IM269001": "12A", "IM269002": "7N"}
    return f


def email(subject: str, body: str, refs: dict, kind: str = "internal") -> dict:
    return {"subject": subject, "body": body, "references": {"jobs": [], "bls": [], "containers": [], **refs}, "sender_kind": kind, "sender_party": ""}


def test_container_numbers_beat_a_wrong_job_number():
    out = link_message(email("Update IM269001", "DEMU1000002 is ready", {"jobs": ["IM269001"], "containers": ["DEMU1000002"]}), facts(), {}, "email x", None)
    assert out.jobs == {"IM269002": "container number"}
    assert {job for job, kind, _ in out.notes} == {"IM269001", "IM269002"}


def test_a_job_number_with_another_jobs_vessel_is_not_evidence_for_it():
    row = email("Pre-alert IM269001", "Vessel TEST WAVE 7N ETA Port Klang", {"jobs": ["IM269001"]})
    out = link_message(row, facts(), {}, "email x", None)
    assert "IM269001" not in out.jobs
    assert out.jobs == {"IM269002": "vessel and voyage (the job number in the text is wrong)"}


def test_unknown_job_number_links_nowhere():
    out = link_message(email("IM269099 status?", "any news", {"jobs": ["IM269099"]}), facts(), {}, "email x", None)
    assert out.jobs == {} and out.notes[0][1] == "unknown reference"


def test_carrier_vessel_notice_links_by_voyage():
    row = email("Vessel delay notice - DEMO STAR V.12A", "DEMO STAR V.12A is delayed", {}, kind="carrier")
    out = link_message(row, facts(), {}, "email x", None)
    assert list(out.jobs) == ["IM269001"]


def message(body: str) -> Message:
    return Message(1, "email", "email x", datetime(2026, 6, 15, 9, 0), "internal", "Discrepancy", body)


def test_events_need_a_real_quote_and_a_real_date():
    m = message("While preparing the K1 we found the B/L does not match the invoice. Free time ends 22/06/2026.")
    raw = [
        {"cause": "document_mismatch", "stage": "raised", "milestone": "none", "party": "shipper", "date_text": "", "quote": "the B/L does not match the invoice", "summary": "s"},
        {"cause": "hs_query", "stage": "raised", "milestone": "none", "party": "customs", "date_text": "", "quote": "Customs queried the HS code", "summary": "s"},
        {"cause": "none", "stage": "none", "milestone": "free_time_ends", "party": "carrier", "date_text": "22/06/2026", "quote": "Free time ends 22/06/2026", "summary": "s"},
        {"cause": "none", "stage": "none", "milestone": "free_time_ends", "party": "carrier", "date_text": "23/06/2026", "quote": "Free time ends", "summary": "s"},
        {"cause": "none", "stage": "raised", "milestone": "none", "party": "carrier", "date_text": "", "quote": "Free time ends", "summary": "s"},
    ]
    kept, dropped = check_events(raw, m)
    assert [e["cause"] for e in kept] == ["document_mismatch", "none", "none"]
    assert kept[1]["mentioned_date"] == date(2026, 6, 22)
    assert kept[2]["mentioned_date"] is None
    assert dropped["quote not in the message"] == 1 and dropped["no cause and no milestone"] == 1


def event(i, on, kind, cause="", stage="", source="s", made_by="model", mentioned=None) -> Event:
    return Event(i, on, mentioned, kind, cause, stage, "", "", "q", source, made_by)


def test_hold_ends_at_the_first_real_end_event():
    raised = event(1, date(2026, 6, 12), "gate_out", "haulier_unavailable", "raised", "email a", mentioned=date(2026, 6, 17))
    finding = Finding(CAUSES["haulier_unavailable"], evidence=[raised])
    events = [
        raised,
        event(2, date(2026, 6, 13), "gate_out", source="email b", mentioned=date(2026, 6, 20)),
        event(3, date(2026, 6, 17), "gate_out", source="container list", made_by="code"),
    ]
    _hold_for(finding, events, closed=True)
    assert (finding.start, finding.end) == (date(2026, 6, 12), date(2026, 6, 17))


def test_closed_job_with_no_end_is_not_open():
    raised = event(1, date(2026, 6, 12), "cause", "rolled", "raised")
    finding = Finding(CAUSES["rolled"], evidence=[raised])
    _hold_for(finding, [raised], closed=True)
    assert finding.end is None and not finding.open
    _hold_for(Finding(CAUSES["rolled"], evidence=[raised]), [raised], closed=False)


def tariff() -> list[TariffTier]:
    return [
        TariffTier("DEMO", "Demo Line", 5, 4, 5, Decimal("80"), Decimal("160"), date(2026, 1, 1), SRC),
        TariffTier("DEMO", "Demo Line", 5, 4, None, Decimal("130"), Decimal("260"), date(2026, 1, 1), SRC),
    ]


def box(discharged, returned) -> ContainerRow:
    return ContainerRow("IM269001", "DEMU1000001", "DEMU1000001", True, "40", "GP", "", discharged, None, None, returned, SRC)


def test_dnd_days_tiers_and_split_by_pol01():
    charge = dnd.container_charge(box(date(2026, 6, 17), date(2026, 6, 28)), "import", "DEMO", tariff(), date(2026, 11, 20))
    assert (charge.days_used, charge.chargeable_days, charge.amount) == (11, 6, Decimal("1060.00"))
    dnd.split_by_cause(charge, [dnd.Hold("document_mismatch", date(2026, 6, 15), date(2026, 6, 20))], date(2026, 11, 20))
    share = charge.shares[0]
    assert (share.hold_days, share.days_caused, share.amount) == (3, 3, Decimal("530.00"))
    assert charge.unexplained_days == 3


def test_overlapping_holds_go_to_a_supervisor():
    charge = dnd.container_charge(box(date(2026, 6, 17), date(2026, 6, 28)), "import", "DEMO", tariff(), date(2026, 11, 20))
    holds = [dnd.Hold("hs_query", date(2026, 6, 17), date(2026, 6, 25)), dnd.Hold("duty_unpaid", date(2026, 6, 20), date(2026, 6, 27))]
    dnd.split_by_cause(charge, holds, date(2026, 11, 20))
    assert any("supervisor decides" in n for n in charge.notes)


def test_running_charge_counts_to_the_as_of_date():
    charge = dnd.container_charge(box(date(2026, 11, 10), None), "import", "DEMO", tariff(), date(2026, 11, 20))
    assert charge.running and charge.days_used == 10 and charge.chargeable_days == 5


def test_pick_checks_catch_made_up_numbers_and_evidence():
    text = "Job IM269001 ... D&D 6 chargeable days, RM 1,060.00. E1: 15/06/2026 email"
    ids = {"E1": "document_mismatch"}
    good = {"cause": "document_mismatch", "confidence": "high", "explanation": "The B/L did not match [E1], 6 chargeable days.", "evidence_ids": ["E1"]}
    assert check_pick(good, text, ids) == []
    bad = {"cause": "document_mismatch", "confidence": "high", "explanation": "Held 9 days [E7].", "evidence_ids": []}
    problems = check_pick(bad, text, ids)
    assert any("E7" in p for p in problems) and any("writes 9" in p for p in problems)


def test_no_findings_means_not_enough_evidence():
    a = Answer({"job_no": "IM269001"}, date(2026, 11, 20), [], [], [], [], None, [], [], [], [], [], {})
    assert rules_pick(a).cause == NOT_ENOUGH
