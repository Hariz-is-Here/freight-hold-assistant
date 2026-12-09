from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fha.readers.legacy import ContainerRow
from fha.readers.refdata import TariffTier

CENT = Decimal("0.01")
PAYER = {
    "classification": ("Consignee", "POL-01 v2 section 3"),
    "valuation": ("Consignee", "POL-01 v2 section 3"),
    "permit": ("Consignee", "POL-01 v2 section 3"),
    "duty": ("Consignee", "POL-01 v2 section 3"),
    "examination": ("Consignee; a waiver may be requested by a supervisor", "POL-01 v2 sections 3 and 4.1"),
    "freight_unpaid": ("Billed to consignee; recoverable from shipper", "POL-01 v2 section 3"),
    "document_error": ("Billed to consignee; recoverable from shipper", "POL-01 v2 section 3"),
    "congestion": ("Claim from carrier or terminal", "POL-01 v2 section 3"),
    "company_haulier": ("Company, with supervisor approval", "POL-01 v2 section 3"),
    "rollover": ("Claim from carrier", "POL-01 v2 section 3"),
    "empty_shortage": ("Claim from carrier", "POL-01 v2 section 3"),
}


@dataclass
class TierCharge:
    days: int
    rate: Decimal
    amount: Decimal


@dataclass
class Hold:
    cause: str
    start: date
    end: date | None
    evidence: str = ""


@dataclass
class CauseShare:
    cause: str
    hold_days: int
    days_caused: int
    amount: Decimal
    payer: str
    citation: str
    evidence: str = ""


@dataclass
class ContainerCharge:
    container_no: str
    size: str
    basis: str
    start: date
    end: date
    running: bool
    free_days: int
    days_used: int
    chargeable_days: int
    tiers: list[TierCharge]
    amount: Decimal
    carrier: str
    citation: str
    shares: list[CauseShare] = field(default_factory=list)
    unexplained_days: int = 0
    notes: list[str] = field(default_factory=list)


def tiers_for(tariff: list[TariffTier], carrier: str, on: date) -> list[TariffTier]:
    rows = [t for t in tariff if t.carrier_code == carrier and t.valid_from <= on]
    if not rows:
        return []
    newest = max(t.valid_from for t in rows)
    return [t for t in rows if t.valid_from == newest]


def tier_charges(days: int, tiers: list[TariffTier], size: str) -> list[TierCharge]:
    charges, left = [], days
    for tier in tiers:
        if left <= 0:
            break
        rate = tier.rate_20 if size.startswith("20") else tier.rate_40
        take = left if tier.tier_days is None else min(left, tier.tier_days)
        charges.append(TierCharge(take, rate, (rate * take).quantize(CENT)))
        left -= take
    return charges


def container_charge(row: ContainerRow, direction: str, carrier: str, tariff: list[TariffTier], as_of: date) -> ContainerCharge | None:
    if direction == "import":
        start, end, basis = row.discharged, row.empty_returned, "import combined demurrage and detention, from discharge to empty return"
        citation = "TAR-01 v3 section 1.2 and section 2"
    else:
        start, end, basis = row.gate_out, row.gate_in, "export detention, from empty pick-up to full return to the terminal"
        citation = "TAR-01 v3 section 1.3 and section 2"
    if start is None:
        return None
    running = end is None
    end = end or as_of
    tiers = tiers_for(tariff, carrier, start)
    if not tiers:
        charge = ContainerCharge(row.container_no, row.size, basis, start, end, running, 0, 0, 0, [], Decimal(0), carrier, citation)
        charge.notes.append(f"no tariff for carrier {carrier} on {start:%d/%m/%Y}")
        return charge
    free = tiers[0].import_free_days if direction == "import" else tiers[0].export_free_days
    used = max(0, (end - start).days)
    chargeable = max(0, used - free)
    parts = tier_charges(chargeable, tiers, row.size)
    amount = sum((p.amount for p in parts), Decimal(0))
    charge = ContainerCharge(row.container_no, row.size, basis, start, end, running, free, used, chargeable, parts, amount, carrier, citation + " and section 3")
    if running:
        charge.notes.append(f"still running: counted up to {as_of:%d/%m/%Y}")
    return charge


def split_by_cause(charge: ContainerCharge, holds: list[Hold], as_of: date) -> ContainerCharge:
    charge.shares = []
    if charge.chargeable_days == 0 or not holds:
        charge.unexplained_days = charge.chargeable_days
        return charge
    for hold in holds:
        end = hold.end or as_of
        hold_days = max(0, (min(end, charge.end) - max(hold.start, charge.start)).days)
        days = min(charge.chargeable_days, hold_days)
        amount = (charge.amount * days / charge.chargeable_days).quantize(CENT, rounding=ROUND_HALF_UP)
        payer, citation = PAYER.get(hold.cause, ("Not set by POL-01, a supervisor decides", "POL-01 v2 section 3"))
        charge.shares.append(CauseShare(hold.cause, hold_days, days, amount, payer, citation + "; split by POL-01 v2 sections 2.2 and 2.3", hold.evidence))
    total_days = sum(s.days_caused for s in charge.shares)
    if total_days > charge.chargeable_days:
        charge.notes.append(
            f"the holds add up to {total_days} days, more than the {charge.chargeable_days} chargeable days. POL-01 does not say how to split overlapping holds, so a supervisor decides"
        )
    charge.unexplained_days = max(0, charge.chargeable_days - total_days)
    return charge
