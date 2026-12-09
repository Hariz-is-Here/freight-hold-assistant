from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from fha.readers.refdata import TariffTier

CENT = Decimal("0.01")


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
    payer: str = ""
    citation: str = ""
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


def container_charge(row, direction: str, carrier: str, tariff: list[TariffTier], as_of: date, tariff_doc: str = "TAR-01 v3") -> ContainerCharge | None:
    if direction == "import":
        start, end, basis = row.discharged, row.empty_returned, "import combined demurrage and detention, from discharge to empty return"
        citation = f"{tariff_doc} sections 1.2, 2 and 3"
    else:
        start, end, basis = row.gate_out, row.gate_in, "export detention, from empty pick-up to full return to the terminal"
        citation = f"{tariff_doc} sections 1.3, 2 and 3"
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
    charge = ContainerCharge(row.container_no, row.size, basis, start, end, running, free, used, chargeable, parts, amount, carrier, citation)
    if running:
        charge.notes.append(f"still running: counted up to {as_of:%d/%m/%Y}")
    return charge


def split_by_cause(charge: ContainerCharge, holds: list[Hold], as_of: date, policy: str = "POL-01 v2") -> ContainerCharge:
    charge.shares = []
    if charge.chargeable_days == 0 or not holds:
        charge.unexplained_days = charge.chargeable_days
        return charge
    for hold in holds:
        end = hold.end or as_of
        hold_days = max(0, (min(end, charge.end) - max(hold.start, charge.start)).days)
        days = min(charge.chargeable_days, hold_days)
        amount = (charge.amount * days / charge.chargeable_days).quantize(CENT, rounding=ROUND_HALF_UP)
        payer = hold.payer or "Not set by the policy, a supervisor decides"
        citation = (hold.citation or f"{policy} section 3") + f"; split by {policy} sections 2.2 and 2.3"
        charge.shares.append(CauseShare(hold.cause, hold_days, days, amount, payer, citation, hold.evidence))
    total_days = sum(s.days_caused for s in charge.shares)
    if total_days > charge.chargeable_days:
        charge.notes.append(
            f"the holds add up to {total_days} days, more than the {charge.chargeable_days} chargeable days. {policy} does not say how to split overlapping holds, so a supervisor decides"
        )
    charge.unexplained_days = max(0, charge.chargeable_days - total_days)
    return charge
