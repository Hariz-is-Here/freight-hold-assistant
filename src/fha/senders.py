from dataclasses import dataclass

from fha.readers.common import read_lines


@dataclass(frozen=True)
class Sender:
    kind: str
    party_id: str | None = None


class SenderBook:
    def __init__(self, company_domain: str, party_domains: dict[str, tuple[str, str]], carrier_words: set[str]):
        self.company_domain = company_domain.lower()
        self.party_domains = party_domains
        self.carrier_words = carrier_words

    def classify(self, address: str) -> Sender:
        domain = address.rsplit("@", 1)[-1].lower() if "@" in address else ""
        if not domain:
            return Sender("unknown")
        if domain == self.company_domain:
            return Sender("internal")
        if domain in self.party_domains:
            party_id, party_type = self.party_domains[domain]
            return Sender("customer" if party_type == "LOCAL" else "overseas party", party_id)
        name = domain.split(".")[0]
        if name.endswith("-agency") or any(w in name for w in self.carrier_words):
            return Sender("carrier")
        if "customs" in name or "kastam" in name:
            return Sender("customs")
        if "terminal" in name or "port" in name:
            return Sender("terminal")
        if "depot" in name:
            return Sender("depot")
        if any(w in name for w in ("haul", "transport", "trucking", "lorry")):
            return Sender("haulier")
        return Sender("other")


def build(parties: list[dict], company_domain: str, carriers: set[str]) -> SenderBook:
    domains = {}
    for row in parties:
        email = (row.get("EMAIL") or "").strip().lower()
        if "@" in email:
            domains[email.rsplit("@", 1)[-1]] = (row["PARTYID"], row.get("PTYPE", ""))
    words = {w.lower() for c in carriers for w in c.split() if len(w) >= 5}
    return SenderBook(company_domain, domains, words)
