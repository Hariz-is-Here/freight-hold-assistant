from fha.knowledge.build import PAGE_BREAK, is_boilerplate, split_sections
from fha.knowledge.search import Hit, check, merge, relevant, sources_text


def hit(i, source="procedure", **extra):
    return Hit(i, source, "SOP-IMP-07", 3, "Document mismatch", "2.2", "Charges", 1, "f.pdf", {}, "text", **extra)


def lines(*parts: str) -> str:
    return "\n".join(parts) + "\n"


def test_sections_keep_their_page_and_drop_page_furniture():
    page1 = lines(
        "Document mismatch",
        "Document SOP-IMP-07, version 3. Effective 01/01/2026. Status: Current.",
        "1. Purpose",
        "1.1 Why this exists.",
        "2. Who pays",
        "Goods",
        "Paid by",
        "Company | SOP-IMP-07 version 3 | INTERNAL",
        "Page 1 of 2",
    )
    page2 = lines("2.1 The consignee pays", "unless the shipper erred.", "3. Done when 3. appears mid text", "3.1 Close it.")
    parts = split_sections(page1 + PAGE_BREAK + page2)
    assert [(s, h, p) for s, h, p, _ in parts] == [("1.1", "Purpose", 1), ("2", "Who pays", 1), ("2.1", "Who pays", 2), ("3.1", "Done when 3. appears mid text", 2)]
    assert parts[1][3] == "Goods Paid by"
    assert parts[2][3] == "The consignee pays unless the shipper erred."


def test_section_numbers_must_follow_on():
    parts = split_sections(lines("1. Customer question", "Why?", "5. not a heading", "2. What happened", "Late."))
    assert [(s, t) for s, _, _, t in parts] == [("1", "Why? 5. not a heading"), ("2", "Late.")]


def test_boilerplate_lines():
    assert is_boilerplate("Page 2 of 4")
    assert is_boilerplate("Training document for a training exercise. Not real rules.")
    assert not is_boilerplate("2.2 Weight differs by more than 1%.")


def test_merge_rewards_chunks_found_both_ways():
    a, b, c = hit(1, terms=3), hit(2, terms=1), hit(3, similarity=0.7)
    both = hit(2, similarity=0.8)
    assert [h.id for h in merge([a, b], [both, c])][0] == 2


def test_relevance_gate():
    assert relevant(hit(1, similarity=0.62), 2, True)
    assert relevant(hit(1, terms=2, similarity=0.53), 2, True)
    assert not relevant(hit(1, terms=1, similarity=0.56), 2, True)
    assert not relevant(hit(1, terms=5, similarity=0.3), 2, True)
    assert relevant(hit(1, terms=2), 2, False)
    assert not relevant(hit(1, terms=1), 2, False)


def test_answer_checks_catch_made_up_sources():
    ids = {"P1": hit(1), "C1": hit(2, "case")}
    assert check({"found": True, "answer": "Ask for a corrected B/L [P1].", "sources": ["P1"]}, ids) == []
    assert check({"found": True, "answer": "Waive it [P4].", "sources": []}, ids)
    assert check({"found": True, "answer": "Waive it.", "sources": []}, ids)
    assert check({"found": False, "answer": "", "sources": []}, ids) == []
    assert check({"found": True, "answer": "Call [PHONE_0014] [C1].", "sources": ["C1"]}, ids)


def test_sources_are_labelled_rules_or_history():
    text, ids = sources_text([hit(1)], [hit(2, "case")])
    assert "PROCEDURES (current rules)" in text and "CLOSED CASES (history, not rules)" in text
    assert list(ids) == ["P1", "C1"]
