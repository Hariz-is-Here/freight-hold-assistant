from decimal import Decimal

from fha.readers.documents import Document, Party
from fha.readers.ocr import OcrFile, OcrPage
from fha.readers.scans import Known, ScanDoc, link_scan, read_fields, split_bundle
from fha.shipments.mismatch import check_documents

NAMES = ("Zorvat Trading Sdn Bhd", "Qelmin Exports Ltd", "Brask Holdings Sdn Bhd")


def parties(text: str) -> list[str]:
    found = [(text.find(n), n) for n in NAMES if n in text]
    return [n for _, n in sorted(found)]


def page(number: int, kind: str, text: str = "words", id_card: bool = False, confidence: float = 90.0) -> OcrPage:
    return OcrPage(number, 0, confidence, 50, 2, kind, id_card, False, "" if id_card else text)


def known() -> Known:
    k = Known()
    k.add("IM260055", "job", "IM260055")
    k.add("IM260056", "job", "IM260056")
    k.add("PLCN26188348", "bl", "IM260056")
    k.add("KMRU1436089", "container", "IM260056")
    k.add("FQVU6626207", "container", "IM260056")
    k.add("XQZU5833811", "container", "IM260055")
    return k


OCR_BL = """BILL OF
B/L NO. VESSEL / VOYAGE DATE OF ISSUE
PLCN26I88348 PELICAN BAY V.43E 07/06/2026
SHIPPER CONSIGNEE
Qelmin Exports Ltd Zorvat Trading Sdn Bhd
FREIGHT TERMS PACKAGES GROSS WEIGHT
PREPAID 47 CARTONS 2,017.7 KGS
CONTAINER / SEAL
KMRU 1436089 / E754298
FOVU6626207 / E754299"""


def test_bundle_pages_split_by_kind_and_id_pages_are_dropped():
    scan = OcrFile("scan_x.pdf", [page(1, "INV"), page(2, ""), page(3, "ID", id_card=True), page(4, "PL"), page(5, "PL")])
    docs, id_pages = split_bundle(scan)
    assert [(d.kind, d.pages) for d in docs] == [("INV", [1, 2]), ("PL", [4, 5])]
    assert id_pages == 1


def test_scan_links_through_ocr_damaged_numbers():
    doc = ScanDoc("scan_x.pdf", [1], "BL", 88.0, "plain", OCR_BL)
    link = link_scan(doc, known())
    assert link.job_no == "IM260056"
    assert link.matched["bl"] == ["PLCN26188348"]
    assert link.matched["container"] == ["FQVU6626207", "KMRU1436089"]


def test_short_numbers_need_an_exact_match():
    k = known()
    assert k.match("IM260056") == "IM260056"
    assert k.match("IM260057") is None
    assert link_scan(ScanDoc("s.pdf", [1], "DO_HOLD", 90.0, "plain", "Ref: IM260057"), k).job_no is None


def test_numbers_pointing_at_two_jobs_are_not_guessed():
    doc = ScanDoc("s.pdf", [1], "PL", 90.0, "plain", "KMRU1436089\nXQZU5833811")
    link = link_scan(doc, known())
    assert link.job_no is None and "more than one job" in link.note


def test_fields_are_read_from_an_ocr_layout():
    doc = ScanDoc("scan_x.pdf", [2], "BL", 88.0, "plain", OCR_BL)
    out = read_fields(doc, link_scan(doc, known()), "import", parties)
    assert out.gross_kg == Decimal("2017.7")
    assert (out.packages, out.package_unit) == (Decimal("47"), "CARTONS")
    assert out.parties["consignee"].name == "Zorvat Trading Sdn Bhd"
    assert out.extra["from_scan"] and out.extra["scan_pages"] == "2"


def test_low_confidence_scans_give_no_numbers():
    doc = ScanDoc("scan_x.pdf", [1], "BL", 52.0, "wide", OCR_BL)
    out = read_fields(doc, link_scan(doc, known()), "import", parties)
    assert out.gross_kg is None and out.packages is None
    assert any("low confidence" in p for p in out.problems)


def test_a_party_line_with_a_missing_name_is_not_guessed():
    text = "SHIPPER CONSIGNEE\nSome Unknown Shipper Zorvat Trading Sdn Bhd"
    doc = ScanDoc("s.pdf", [1], "BL", 90.0, "plain", text)
    out = read_fields(doc, link_scan(doc, known()), "import", parties)
    assert "consignee" not in out.parties


def _text_doc(kind: str, **values) -> Document:
    return Document(file=f"{kind}.pdf", kind=kind, **values)


def _scan_doc(kind: str, **values) -> Document:
    doc = Document(file="scan_y.pdf", kind=kind, **values)
    doc.extra.update({"from_scan": True, "scan_pages": "3"})
    return doc


def test_scan_values_join_the_check_with_a_note():
    docs = [
        _text_doc("BL", gross_kg=Decimal("2017.7"), parties={"consignee": Party("consignee", "Zorvat Trading Sdn Bhd")}),
        _scan_doc("PL", gross_kg=Decimal("2417.7"), parties={"consignee": Party("consignee", "Brask Holdings Sdn Bhd")}),
    ]
    check = check_documents(docs, "import")
    fields = {m.field: m for m in check.mismatches}
    assert "gross weight" in fields and "consignee name" in fields
    assert "check the scan" in fields["gross weight"].note
    assert any(s.kind == "PL scan" and s.file == "scan_y.pdf page 3" for s in fields["gross weight"].seen)
    assert "PL" not in check.missing


def test_text_pdf_is_preferred_and_scan_containers_are_not_compared():
    docs = [
        _text_doc("BL", containers=["KMRU1436089", "FQVU6626207"]),
        _scan_doc("BL", containers=["KMRU1436089"]),
        _scan_doc("K1", containers=["KMRU1436089"]),
    ]
    check = check_documents(docs, "import")
    assert not any(m.field == "containers" for m in check.mismatches)


def test_invoice_numbers_survive_ocr_and_bundle_parts_follow_the_linked_one():
    from fha.readers.scans import invoice_numbers, link_all

    assert invoice_numbers("INVOICE NO. DATE\nS1-26-4O29 01/07/2026") == {"SI264029"}
    k = known()
    pl = ScanDoc("scan_b.pdf", [1], "PL", 90.0, "plain", "INVOICE REF.\nSI-26-4029\nKMRU1436089")
    inv = ScanDoc("scan_c.pdf", [1], "INV", 90.0, "plain", "INVOICE No. DATE\nS1-26-4029 01/07/2026")
    bl = ScanDoc("scan_d.pdf", [1], "BL", 90.0, "plain", "PLCN26188348")
    note = ScanDoc("scan_d.pdf", [2], "INV", 90.0, "plain", "TOTAL (CFR): USD 12,432.39")
    result = {id(p): l for p, l in link_all([[pl], [inv], [bl, note]], k)}
    assert result[id(inv)].job_no == "IM260056"
    assert result[id(note)].job_no == "IM260056" and "same scan file" in result[id(note)].how


def test_a_one_digit_invoice_misread_does_not_link():
    k = known()
    k.add("SI-26-2159", "invoice", "IM260056")
    inv = ScanDoc("scan_e.pdf", [1], "INV", 90.0, "plain", "INVOICE No. DATE\nSI-26-2189 14/06/2026")
    assert link_scan(inv, k).job_no is None
