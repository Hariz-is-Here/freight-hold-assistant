from dataclasses import dataclass

CUSTOMS_DONE = ("customs_approved", "customs_released")


@dataclass(frozen=True)
class Cause:
    code: str
    label: str
    direction: str
    procedure: str
    recognise: str
    payer: str
    payer_source: str
    ends_on: tuple[str, ...]
    party: str


CAUSES = {
    c.code: c
    for c in [
        Cause("hs_query", "Customs query on the HS code", "import", "SOP-IMP-01", "section 2", "Consignee", "POL-01 section 3", CUSTOMS_DONE, "customs"),
        Cause("valuation_query", "Customs valuation query", "import", "SOP-IMP-02", "section 2", "Consignee", "POL-01 section 3", CUSTOMS_DONE, "customs"),
        Cause(
            "examination",
            "Customs physical examination",
            "import",
            "SOP-IMP-03",
            "section 2",
            "Consignee; only a supervisor may request a waiver from the carrier",
            "POL-01 sections 3 and 4.1",
            ("customs_released",),
            "customs",
        ),
        Cause("import_permit", "Import permit or agency approval pending", "import", "SOP-IMP-04", "section 2", "Consignee", "POL-01 section 3", ("permit_approved",), "agency"),
        Cause("duty_unpaid", "Duty and tax not paid yet", "import", "SOP-IMP-05", "section 2", "Consignee", "POL-01 section 3", ("customs_released",), "customer"),
        Cause(
            "do_held",
            "Delivery order held by the shipping line",
            "import",
            "SOP-IMP-06",
            "section 2",
            "Billed to the consignee, who may recover it from the shipper",
            "POL-01 section 3",
            ("do_released", "gate_out"),
            "carrier",
        ),
        Cause(
            "document_mismatch",
            "Documents do not match",
            "import",
            "SOP-IMP-07",
            "section 2",
            "Billed to the consignee, recoverable from the party who made the error (usually the shipper)",
            "POL-01 section 3 and SOP-IMP-07 section 5.1",
            ("do_released",),
            "shipper",
        ),
        Cause("vessel_delay", "Vessel delay", "import", "SOP-IMP-08", "section 2.1", "No D&D arises from a vessel delay", "SOP-IMP-08 section 6.1", ("discharged",), "carrier"),
        Cause("congestion", "Port or yard congestion", "import", "SOP-IMP-08", "section 2.2", "Claim from the carrier or terminal", "POL-01 section 3", ("gate_out",), "terminal"),
        Cause("consignee_not_ready", "Consignee asked to delay delivery", "import", "SOP-IMP-09", "section 2.1", "Consignee", "SOP-IMP-09 section 6.1", ("gate_out",), "customer"),
        Cause(
            "haulier_unavailable",
            "No haulier or trailer available",
            "import",
            "SOP-IMP-09",
            "section 2.2",
            "Company, with supervisor approval, when the company booked the haulier",
            "POL-01 section 3 and SOP-IMP-09 section 6.2",
            ("gate_out",),
            "haulier",
        ),
        Cause("late_documents", "Documents late for the cut-off", "export", "SOP-EXP-01", "section 2.1", "Exporter", "SOP-EXP-01 section 6.1", ("gate_in",), "customer"),
        Cause("vgm_missing", "Verified gross mass (VGM) not filed", "export", "SOP-EXP-01", "section 2.2", "Exporter", "SOP-EXP-01 section 6.1", ("gate_in",), "customer"),
        Cause("k2_query", "Customs query on the export declaration", "export", "SOP-EXP-02", "section 2.1", "Exporter", "SOP-EXP-02 section 6.1", ("customs_approved", "gate_in"), "customs"),
        Cause("export_permit", "Export licence or certificate pending", "export", "SOP-EXP-02", "section 2.2", "Exporter", "SOP-EXP-02 section 6.1", ("permit_approved",), "agency"),
        Cause("rolled", "Booking rolled to a later vessel by the carrier", "export", "SOP-EXP-03", "section 2.1", "Claim from the carrier", "POL-01 section 3", ("loaded",), "carrier"),
        Cause("empty_shortage", "No empty container at the depot", "export", "SOP-EXP-03", "section 2.2", "Claim from the carrier", "POL-01 section 3", ("gate_out",), "carrier"),
    ]
}

CONFLICTING = [
    ({"rolled"}, {"late_documents", "vgm_missing"}, "the carrier says the booking was rolled, but there is also evidence the exporter missed the cut-off"),
    ({"congestion"}, {"consignee_not_ready", "haulier_unavailable"}, "congestion and a consignee or haulier delay are both recorded for the same shipment"),
]

MILESTONES = (
    "vessel_eta_changed",
    "discharged",
    "customs_approved",
    "customs_released",
    "permit_approved",
    "do_released",
    "gate_out",
    "gate_in",
    "empty_returned",
    "loaded",
    "next_sailing",
    "free_time_ends",
    "dnd_invoiced",
    "customer_chasing",
    "none",
)

PARTIES = ("carrier", "customs", "agency", "customer", "shipper", "haulier", "terminal", "company", "unknown")


def for_direction(direction: str) -> dict[str, Cause]:
    return {code: c for code, c in CAUSES.items() if c.direction == direction}


def cite(text: str, versions: dict[str, int]) -> str:
    out = text
    for code, version in versions.items():
        out = out.replace(f"{code} ", f"{code} v{version} ")
    return out
