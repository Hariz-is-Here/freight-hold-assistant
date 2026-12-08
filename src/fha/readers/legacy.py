import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from fha.readers.common import ReadResult, SetAside, Source, normalise_container, parse_date, parse_decimal, read_lines

JOB_LINE = re.compile(
    r"^(?P<job>(?:EX|IM)\d{6})\s+(?P<dir>[IE])\s+(?P<customer>.*?)\s*(?P<bl>[A-Z]{4}\d{8})\s+"
    r"(?P<vessel>.+?)\s+(?P<date>\d{2}\.\d{2}\.\d{4})\s+(?P<status>[A-Z]{3})\s*$"
)


@dataclass
class JobRow:
    job_no: str
    direction: str
    customer_name: str
    bl_no: str
    vessel: str
    eta_etd: date | None
    status: str
    source: Source


@dataclass
class ContainerRow:
    job_no: str
    container_no: str
    container_raw: str
    check_digit_ok: bool
    size: str
    type: str
    seal: str
    discharged: date | None
    gate_out: date | None
    gate_in: date | None
    empty_returned: date | None
    source: Source


@dataclass
class ChargeRow:
    job_no: str
    line_no: int
    code: str
    description: str
    currency: str
    amount: Decimal
    rate: Decimal
    invoice_no: str
    posted: date | None
    source: Source

    @property
    def amount_myr(self) -> Decimal:
        return (self.amount * self.rate).quantize(Decimal("0.01"))


@dataclass
class ChargeTotal:
    job_no: str
    amount: Decimal
    source: Source


def read_job_list(path: Path) -> ReadResult:
    lines, _ = read_lines(path)
    result = ReadResult()
    for number, line in enumerate(lines, start=1):
        source = Source(path.name, line=number)
        if not line.strip():
            continue
        m = JOB_LINE.match(line.rstrip())
        if m:
            result.rows.append(
                JobRow(
                    job_no=m["job"],
                    direction="import" if m["dir"] == "I" else "export",
                    customer_name=m["customer"].strip(),
                    bl_no=m["bl"],
                    vessel=m["vessel"].strip(),
                    eta_etd=parse_date(m["date"]),
                    status=m["status"],
                    source=source,
                )
            )
            continue
        stripped = line.strip()
        if "PAGE" in stripped and "JOB" in stripped:
            reason = "page header"
        elif stripped.startswith("JOB NO"):
            reason = "column heading"
        elif set(stripped) <= {"-", "="}:
            reason = "rule line"
        elif "SUBTOTAL" in stripped:
            reason = "subtotal"
        else:
            reason = "not a job line"
        result.set_aside.append(SetAside(source, reason))
    return result


def read_container_list(path: Path) -> ReadResult:
    lines, _ = read_lines(path)
    result = ReadResult()
    for number, line in enumerate(lines, start=1):
        source = Source(path.name, line=number)
        if not line.strip():
            continue
        cells = [c.strip() for c in line.split(";")]
        if len(cells) != 9:
            result.set_aside.append(SetAside(source, "page header or break"))
            continue
        if cells[0] == "JOB":
            result.set_aside.append(SetAside(source, "column heading"))
            continue
        container = normalise_container(cells[1])
        if not re.fullmatch(r"(EX|IM)\d{6}", cells[0]) or container is None:
            result.set_aside.append(SetAside(source, "unreadable job or container number"))
            continue
        result.rows.append(
            ContainerRow(
                job_no=cells[0],
                container_no=container[0],
                container_raw=cells[1],
                check_digit_ok=container[1],
                size=cells[2],
                type=cells[3],
                seal=cells[4],
                discharged=parse_date(cells[5]),
                gate_out=parse_date(cells[6]),
                gate_in=parse_date(cells[7]),
                empty_returned=parse_date(cells[8]),
                source=source,
            )
        )
    return result


def read_charges(path: Path) -> tuple[ReadResult, list[ChargeTotal]]:
    lines, _ = read_lines(path)
    result = ReadResult()
    totals = []
    for number, line in enumerate(lines, start=1):
        source = Source(path.name, line=number)
        if not line.strip():
            continue
        cells = [c.strip() for c in line.split(";")]
        if cells[0] == "JOB":
            result.set_aside.append(SetAside(source, "column heading"))
            continue
        if cells[0].startswith("TOTAL"):
            job = cells[0].split()[-1]
            totals.append(ChargeTotal(job, parse_decimal(cells[5], ","), source))
            result.set_aside.append(SetAside(source, "job total"))
            continue
        if len(cells) != 9 or not re.fullmatch(r"(EX|IM)\d{6}", cells[0]):
            result.set_aside.append(SetAside(source, "not a charge line"))
            continue
        amount = parse_decimal(cells[5], ",")
        rate = parse_decimal(cells[6], ",") or Decimal(1)
        if amount is None:
            result.set_aside.append(SetAside(source, "amount unreadable"))
            continue
        result.rows.append(
            ChargeRow(
                job_no=cells[0],
                line_no=int(cells[1]) if cells[1].isdigit() else 0,
                code=cells[2],
                description=cells[3],
                currency=cells[4],
                amount=amount,
                rate=rate,
                invoice_no=cells[7],
                posted=parse_date(cells[8]),
                source=source,
            )
        )
    return result, totals
