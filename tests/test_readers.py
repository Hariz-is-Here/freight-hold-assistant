from datetime import date
from decimal import Decimal

from openpyxl import Workbook

from fha.readers import common, emails, legacy, se16, tracker


def test_parse_decimal_handles_report_formats():
    assert common.parse_decimal("1.234,50", ",") == Decimal("1234.50")
    assert common.parse_decimal("150,00-", ",") == Decimal("-150.00")
    assert common.parse_decimal("RM 2,500.00") == Decimal("2500.00")
    assert common.parse_decimal("") is None
    assert common.parse_decimal("n/a") is None


def test_parse_date_formats():
    assert common.parse_date("05.11.2026") == date(2026, 11, 5)
    assert common.parse_date("2026-11-05") == date(2026, 11, 5)
    assert common.parse_date("5/11/26") == date(2026, 11, 5)
    assert common.parse_date("5-Nov", year_hint=2026) == date(2026, 11, 5)
    assert common.parse_date("5/11", year_hint=2026) == date(2026, 11, 5)
    assert common.parse_date("31.02.2026") is None
    assert common.parse_date("5-Nov") is None


def test_container_numbers_normalised_and_checked():
    assert common.iso6346_check_digit("CSQU305438") == 3
    assert common.normalise_container("csqu 305438-3") == ("CSQU3054383", True)
    assert common.normalise_container("CSQU3054384") == ("CSQU3054384", False)
    assert common.normalise_container("no container here") is None
    assert common.find_containers("CSQU3054383 and csqu-305438-3, TEST1234560") == ["CSQU3054383", "TEST1234560"]


def test_find_references():
    text = "Re im260001 / B/L ABCD26001234, box CSQU3054383, K1/26/PKG/0001234, PRM000123, DO000456, SI-26-0001"
    refs = common.find_references(text)
    assert refs["jobs"] == ["IM260001"]
    assert refs["bls"] == ["ABCD26001234"]
    assert refs["containers"] == ["CSQU3054383"]
    assert refs["declarations"] == ["K1/26/PKG/0001234"]
    assert refs["permits"] == ["PRM000123"]
    assert refs["delivery_orders"] == ["DO000456"]
    assert refs["invoices"] == ["SI-26-0001"]


def test_read_job_list(tmp_path):
    path = tmp_path / "jobs.txt"
    path.write_text(
        "SELAT TEST JOB LIST                                PAGE 1\n"
        "JOB NO   D CUSTOMER                 B/L NO       VESSEL        ETA/ETD    ST\n"
        "-------------------------------------------------------------------------\n"
        "IM260001 I Contoh Trading Sdn Bhd   ABCD26001234 MV TEST STAR  05.11.2026 HLD\n"
        "EX260002 E Sample Export Co         WXYZ26009876 MV DEMO 12    10.11.2026 BKD\n"
        "                                    SUBTOTAL 2\n",
        encoding="cp1252",
    )
    result = legacy.read_job_list(path)
    assert [j.job_no for j in result.rows] == ["IM260001", "EX260002"]
    assert result.rows[0].direction == "import"
    assert result.rows[0].customer_name == "Contoh Trading Sdn Bhd"
    assert result.rows[1].eta_etd == date(2026, 11, 10)
    assert sorted(s.reason for s in result.set_aside) == ["column heading", "page header", "rule line", "subtotal"]


def test_read_container_list(tmp_path):
    path = tmp_path / "containers.csv"
    path.write_text(
        "JOB;CONTAINER;SIZE;TYPE;SEAL;DISCHARGED;GATE OUT;GATE IN;EMPTY RETURNED\n"
        "IM260001;csqu 305438-3;40;GP;S1;01.11.2026;03.11.2026;;12.11.2026\n"
        "IM260001;CSQU3054384;20;GP;S2;01.11.2026;;;\n"
        "PAGE 2\n",
        encoding="cp1252",
    )
    result = legacy.read_container_list(path)
    assert [c.container_no for c in result.rows] == ["CSQU3054383", "CSQU3054384"]
    assert [c.check_digit_ok for c in result.rows] == [True, False]
    assert result.rows[0].empty_returned == date(2026, 11, 12)
    assert result.rows[1].gate_out is None
    assert len(result.set_aside) == 2


def test_read_charges_and_totals(tmp_path):
    path = tmp_path / "charges.csv"
    path.write_text(
        "JOB;LINE;CODE;DESCRIPTION;CUR;AMOUNT;RATE;INVOICE;POSTED\n"
        "IM260001;1;OFR;OCEAN FREIGHT;USD;1.000,00;4,4531;SI-26-0001;02.11.2026\n"
        "IM260001;2;DEM;DEMURRAGE/DETENTION 4D;MYR;600,00;;SI-26-0001;14.11.2026\n"
        "IM260001;3;CRD;CREDIT NOTE;MYR;50,00-;;SI-26-0002;15.11.2026\n"
        "TOTAL IM260001;;;;;5.003,10;;;\n",
        encoding="cp1252",
    )
    result, totals = legacy.read_charges(path)
    assert [c.amount_myr for c in result.rows] == [Decimal("4453.10"), Decimal("600.00"), Decimal("-50.00")]
    assert totals[0].job_no == "IM260001"
    assert totals[0].amount == sum(c.amount_myr for c in result.rows)


def test_read_se16_table(tmp_path):
    path = tmp_path / "SE16_TEST.txt"
    path.write_text("Table TEST\n\nJOBNO\tSTATUS\nIM260001\tREL\nIM260002\tSUB\textra\n", encoding="cp1252")
    result = se16.read_table(path)
    assert [r["JOBNO"] for r in result.rows] == ["IM260001"]
    assert [s.reason for s in result.set_aside] == ["title line", "field names", "has 3 fields, expected 2"]


def test_read_tracker_sheets(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "NOV 26 (current)"
    ws.append(["Ops tracker November"])
    ws.append(["Job No.", "Consignee", "B/L", "Cntr #", "ETA", "Status / Remarks", "Staff Ujian"])
    ws.append(["im260001", "Contoh Trading", "ABCD26001234", "CSQU3054383", "5-Nov", "HLD - tunggu permit", "Staff Ujian"])
    ws.append([None, None, None, None, None, None, None])
    ws.append(["note only", None, None, None, None, None, None])
    other = wb.create_sheet("EXPORT")
    other.append(["Job", "Shipper", "Booking/BL", "Containers", "ETD", "Status", "Remarks", "PIC"])
    other.append(["EX260002", "Sample Export", "WXYZ26009876", "", "12/11", "BKD", "", "Staff Kenari"])
    path = tmp_path / "tracker.xlsx"
    wb.save(path)
    result = tracker.read_tracker(path, 2026)
    first, second = result.rows
    assert first.job_no == "IM260001"
    assert first.status == "HLD" and first.remarks == "tunggu permit"
    assert first.vessel_date == date(2026, 11, 5)
    assert first.containers == ["CSQU3054383"]
    assert second.vessel_date == date(2026, 11, 12)
    assert second.handler == "Staff Kenari"
    assert {s.reason for s in result.set_aside} == {"sheet title", "no job number"}


def test_read_email(tmp_path):
    path = tmp_path / "m1.eml"
    path.write_bytes(
        b"From: Test Carrier <ops@carrier.example>\r\n"
        b"To: imports@forwarder.example\r\n"
        b"Subject: Re: IM260001 arrival\r\n"
        b"Date: Thu, 05 Nov 2026 09:00:00 +0800\r\n"
        b"Message-ID: <abc@carrier.example>\r\n"
        b"\r\n"
        b"Container CSQU3054383 discharged today.\r\n"
    )
    (tmp_path / "broken.eml").write_bytes(b"\xff" * (emails.MAX_EMAIL_BYTES + 1))
    read, failed = emails.read_emails(tmp_path)
    assert failed == [("broken.eml", "ValueError")]
    mail = read[0]
    assert mail.from_domain == "carrier.example"
    assert mail.references["jobs"] == ["IM260001"]
    assert mail.references["containers"] == ["CSQU3054383"]
    assert mail.sent.date() == date(2026, 11, 5)
