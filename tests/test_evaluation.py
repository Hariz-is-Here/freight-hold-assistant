from fha.evaluation.run import Labels, expected, keys, outcome, reason_kind, score_job


def test_evidence_keys_match_how_sources_are_written():
    assert keys("email 20260615_0015.eml; Ops_Tracker sheet JUN row 14") == {"20260615_0015", "row 14"}
    assert keys("documents/scan_20260707_1747_437.pdf page 2 (scan)") & keys("scan_20260707_1747_437.pdf")


def test_score_job_against_a_label():
    row = {"cause": "hs_query", "evidence": "email 20260615_0015.eml", "dd_days": 4, "dd_amount": "860.00", "mismatches": "gross weight"}
    label = {"cause": "hs_query", "evidence": "email 20260615_0015.eml", "dd_days": "4", "dd_amount": "860", "mismatches": "gross weight; consignee name"}
    score = score_job(row, label)
    assert score["cause_right"] == score["evidence_right"] == score["dd_days_right"] == score["dd_amount_right"] == 1
    assert (score["mismatch_tp"], score["mismatch_fp"], score["mismatch_fn"]) == (1, 0, 1)
    assert score_job(row, None) == {}


def test_blank_dd_label_means_no_dd():
    row = {"cause": "none", "evidence": "", "dd_days": 0, "dd_amount": "0.00", "mismatches": ""}
    score = score_job(row, {"cause": "none", "evidence": "", "dd_days": "", "dd_amount": "", "mismatches": ""})
    assert score["dd_days_right"] == score["dd_amount_right"] == 1 and score["evidence_right"] == ""


def test_expected_outcomes():
    labels = Labels({"IM1": {"cause": "unclear"}, "IM2": {"cause": "hs_query"}})
    assert expected({"expect": "label", "job_no": "IM1"}, labels) == {"manual"}
    assert expected({"expect": "label", "job_no": "IM2"}, labels) == {"draft"}
    assert expected({"expect": "label", "job_no": "IM3"}, labels) == set()
    assert expected({"expect": "ask_or_manual", "job_no": ""}, labels) == {"ask", "manual"}


def test_outcome_and_reason():
    assert outcome({"outcome": "Pending review", "draft": {"action": "ask_reference"}}) == "ask"
    assert outcome({"outcome": "Pending review", "draft": {"action": "reply"}}) == "draft"
    assert outcome({"outcome": "Manual reply needed"}) == "manual"
    assert reason_kind("chat not linked to a customer, so nothing was looked up") == "chat not linked"
    assert reason_kind("AI drafting is switched off") == "AI switched off"
