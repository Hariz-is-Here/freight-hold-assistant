from decimal import Decimal
from pathlib import Path

from fha.linking import link_documents
from fha.readers.documents import parse
from fha.readers.ocr import classify
from fha.shipments.mismatch import check_documents

BL_TEXT = """BILL OF LADING
Orchid Container Line  -  Non-negotiable copy
B/L NO.
ORCH26001234
VESSEL / VOYAGE
DEMO STAR V.12A
DATE OF ISSUE
02/11/2026
SHIPPER
Kenari Exports Ltd
No. 1 Test Road, Testville
CONSIGNEE
Ujian Trading Sdn. Bhd.
Lot 1, Jalan Ujian, Klang, Malaysia
NOTIFY PARTY
Ujian Trading Sdn Bhd
PORT OF LOADING
Testport
PORT OF DISCHARGE
Port Klang
CONTAINER / SEAL
CSQU3054383 / S12345 / 40'GP
FREIGHT TERMS
COLLECT
PACKAGES
120 CARTONS
GROSS WEIGHT
2,000.0 KGS
Description of goods: TEST BEARINGS
Measurement: 12.50 CBM
"""

PL_TEXT = """PACKING LIST
Kenari Exports Ltd
INVOICE REF.
SI-26-0001
DATE
01/11/2026
B/L
ORCH26001234
CONSIGNEE
Ujian Trading Sdn Bhd
CONTAINER(S)
CSQU3054383
Description
Cartons
Net kg
Gross kg
Test bearings
120
1,900.0
{gross}
TOTAL: 120 cartons   Net 1,900.0 kg   Gross {gross} kg   12.50 CBM
"""

INV_TEXT = """COMMERCIAL INVOICE
Kenari Exports Ltd
INVOICE NO.
SI-26-0001
DATE
01/11/2026
INCOTERM
CIF
SELLER
Kenari Exports Ltd
BUYER
{buyer}
Description
Qty
Unit USD
Amount USD
Test bearings
500
2.000
1,000.00
TOTAL (CIF): USD 1,000.00
"""

K1_TEXT = """CUSTOMS DECLARATION FORM K1
Copy generated from customs portal (SMK)
DECLARATION NO.
K1/26/PKL/0001234
STATION
Port Klang - Westport
SUBMITTED
03/11/2026
IMPORTER
Ujian Trading Sdn Bhd
DECLARANT (LICENSED AGENT)
Test Agent Sdn Bhd
VESSEL / B/L
DEMO STAR V.12A / ORCH26001234
CONTAINERS
CSQU3054383
HS CODE
84821000
DESCRIPTION
Test bearings
QUANTITY
500
VALUE (CIF MYR)
4,453.10
EXCHANGE RATE
4.4531
DUTY / TAX MYR
0.00
STATUS: APPROVED / RELEASED
"""


def docs(gross="2,000.0", buyer="Ujian Trading Sdn Bhd"):
    return [
        parse(Path("BL_ORCH26001234.pdf"), BL_TEXT),
        parse(Path("PL_SI-26-0001.pdf"), PL_TEXT.format(gross=gross)),
        parse(Path("INV_SI-26-0001.pdf"), INV_TEXT.format(buyer=buyer)),
        parse(Path("K1_IM260001.pdf"), K1_TEXT),
    ]


def test_fields_are_read():
    bl, pl, inv, k1 = docs()
    assert bl.number == "ORCH26001234" and bl.containers == ["CSQU3054383"]
    assert bl.gross_kg == Decimal("2000.0") and bl.packages == 120 and bl.package_unit == "CARTONS"
    assert bl.parties["consignee"].name == "Ujian Trading Sdn. Bhd."
    assert pl.invoice_ref == "SI-26-0001" and pl.gross_kg == Decimal("2000.0") and pl.packages == 120
    assert inv.value == Decimal("1000.00") and inv.currency == "USD" and inv.packages == 500
    assert k1.number == "K1/26/PKL/0001234" and k1.bl_no == "ORCH26001234" and k1.status == "APPROVED / RELEASED"


def test_links_by_bl_and_invoice():
    links = link_documents(docs(), {"ORCH26001234": "IM260001"}, {}, {})
    assert sorted(d.kind for d in links.documents("IM260001")) == ["BL", "INV", "K1", "PL"]
    assert not links.unlinked


def test_punctuation_and_small_weight_difference_are_not_mismatches():
    check = check_documents(docs(gross="2,015.0"), "import")
    assert check.mismatches == []
    assert {m.field for m in check.cosmetic} == {"consignee name", "gross weight"}


def test_real_mismatches_are_listed():
    check = check_documents(docs(gross="2,100.0", buyer="Ujian Trading (M) Sdn Bhd"), "import")
    fields = {m.field for m in check.mismatches}
    assert fields == {"consignee name", "gross weight"}
    weight = next(m for m in check.mismatches if m.field == "gross weight")
    assert "4.76%" in weight.note and {s.kind for s in weight.seen} == {"BL", "PL"}


def test_ocr_page_classification():
    assert classify("BILL OF LADING\nB/L NO.\nORCH26001234") == ("BL", False)
    assert classify("KAD PENGENALAN\nWARGANEGARA") == ("ID", True)
    assert classify("random words") == ("", False)


def test_ocr_classification_survives_misread_titles():
    assert classify("DELIVER Y ORDER\nDVO NO,\nDO123456")[0] == "DO"
    assert classify("Tanjung Marine\nDIG NO.\nDO123456")[0] == "DO"
    assert classify("PACKING L\nINVOICE REF. DATE")[0] == "PL"
    assert classify("D/O RELEASE HOLD NOTICE\nRef: IM260001")[0] == "DO_HOLD"
    assert classify("CUSTOMS DECLARATION\nSTATUS: APPROVED\nFORM K2")[0] == "K2"
    assert classify("FORM K2\nK2/26/PKL/0001234")[0] == "K2"
    assert classify("INVOICE Ho. DATE\nSI-26-1234 05/06/2026 CFR")[0] == "INV"
