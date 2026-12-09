import json
from collections import Counter

from fha.privacy.mask import Masker


class EgressBlocked(Exception):
    def __init__(self, findings: Counter):
        self.findings = findings
        super().__init__("blocked: personal data in an outgoing request (" + ", ".join(f"{k} x{v}" for k, v in sorted(findings.items())) + ")")


class Guard:
    def __init__(self, masker: Masker):
        self.masker = masker

    def findings(self, text: str) -> Counter:
        return Counter(span.kind for span in self.masker.find(text, noisy=True))

    def check(self, payload) -> None:
        if isinstance(payload, (bytes, bytearray, memoryview)):
            raise EgressBlocked(Counter({"BINARY": 1}))
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
        if "data:image" in text or "image_url" in text or "input_image" in text:
            raise EgressBlocked(Counter({"IMAGE": 1}))
        found = self.findings(text)
        if found:
            raise EgressBlocked(found)
