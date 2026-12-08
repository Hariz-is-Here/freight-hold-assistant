import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from fha.readers.common import Source, parse_date, read_lines


@dataclass
class TariffTier:
    carrier_code: str
    carrier: str
    import_free_days: int
    export_free_days: int
    tier_days: int | None
    rate_20: Decimal
    rate_40: Decimal
    valid_from: date
    source: Source


@dataclass
class HsCode:
    hs_code: str
    description: str
    direction: str
    permit_needed: str
    source: Source


@dataclass
class Procedure:
    doc_code: str
    version: int
    title: str
    effective: date | None
    status: str
    file: str
    source: Source

    @property
    def is_current(self) -> bool:
        return self.status.strip().lower() == "current"


@dataclass
class ClosedCase:
    case_id: str
    closed: date | None
    direction: str
    carrier: str
    job_no: str
    file: str
    source: Source


def _rows(path: Path):
    lines, _ = read_lines(path)
    reader = csv.reader(lines)
    header = None
    for number, row in enumerate(reader, start=1):
        if not row or not any(c.strip() for c in row):
            continue
        if header is None:
            header = [c.strip() for c in row]
            continue
        if len(row) != len(header):
            continue
        yield number, dict(zip(header, (c.strip() for c in row)))


def read_tariff(path: Path) -> list[TariffTier]:
    tiers = []
    for number, row in _rows(path):
        tier = row["tier_days"]
        tiers.append(
            TariffTier(
                carrier_code=row["carrier_code"],
                carrier=row["carrier"],
                import_free_days=int(row["import_combined_free_days"]),
                export_free_days=int(row["export_empty_detention_free_days"]),
                tier_days=int(tier) if tier.isdigit() else None,
                rate_20=Decimal(row["rate_20ft_RM_per_day"]),
                rate_40=Decimal(row["rate_40ft_RM_per_day"]),
                valid_from=date.fromisoformat(row["valid_from"]),
                source=Source(path.name, line=number),
            )
        )
    return tiers


def read_hs_codes(path: Path) -> list[HsCode]:
    return [
        HsCode(
            hs_code=row["hs_code"],
            description=row["description"],
            direction=row["direction"].lower(),
            permit_needed=row["permit_or_approval_needed"],
            source=Source(path.name, line=number),
        )
        for number, row in _rows(path)
    ]


def read_terminals(path: Path) -> dict[str, str]:
    return {row["code"]: row["terminal"] for _, row in _rows(path)}


def read_procedure_register(path: Path) -> list[Procedure]:
    return [
        Procedure(
            doc_code=row["doc_code"],
            version=int(row["version"]),
            title=row["title"],
            effective=parse_date(row["effective_date"]),
            status=row["status"],
            file=row["file"],
            source=Source(path.name, line=number),
        )
        for number, row in _rows(path)
    ]


def read_case_index(path: Path) -> list[ClosedCase]:
    return [
        ClosedCase(
            case_id=row["case_id"],
            closed=parse_date(row["closed_date"]),
            direction=row["direction"].lower(),
            carrier=row["carrier"],
            job_no=row["job_no"],
            file=row["file"],
            source=Source(path.name, line=number),
        )
        for number, row in _rows(path)
    ]
