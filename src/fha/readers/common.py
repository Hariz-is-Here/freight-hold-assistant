import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

CONTAINER_RE = re.compile(r"\b([A-Za-z]{4})[\s-]?(\d{6})[\s-]?(\d)\b")
JOB_RE = re.compile(r"\b(IM|EX)(\d{6})\b", re.I)
BL_RE = re.compile(r"\b([A-Za-z]{4})(\d{8})\b")
INVOICE_RE = re.compile(r"\b([ES]I)-(\d{2})-(\d{4})\b")
DECLARATION_RE = re.compile(r"\b(K[12])/(\d{2})/([A-Z]{3})/(\d{7})\b")
PERMIT_RE = re.compile(r"\bPRM\d{6}\b")
DO_RE = re.compile(r"\bDO\d{6}\b")

ISO6346_VALUES = {}
_value = 10
for _letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _value % 11 == 0:
        _value += 1
    ISO6346_VALUES[_letter] = _value
    _value += 1


@dataclass(frozen=True)
class Source:
    file: str
    line: int | None = None
    sheet: str | None = None
    page: int | None = None

    def label(self) -> str:
        parts = [self.file]
        if self.sheet:
            parts.append(f"sheet {self.sheet}")
        if self.page:
            parts.append(f"page {self.page}")
        if self.line:
            parts.append(f"{'row' if self.sheet else 'line'} {self.line}")
        return ", ".join(parts)


@dataclass
class SetAside:
    source: Source
    reason: str


@dataclass
class ReadResult:
    rows: list = field(default_factory=list)
    set_aside: list = field(default_factory=list)


def read_lines(path: Path) -> tuple[list[str], str]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(encoding).splitlines(), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("cp1252", errors="replace").splitlines(), "cp1252"


def parse_decimal(text, decimal_mark: str = ".") -> Decimal | None:
    if text is None:
        return None
    if isinstance(text, (int, float, Decimal)):
        return Decimal(str(text))
    value = str(text).strip().replace(" ", "")
    if not value:
        return None
    negative = False
    if value.endswith("-"):
        negative, value = True, value[:-1]
    if value.startswith("-"):
        negative, value = not negative, value[1:]
    value = re.sub(r"^(RM|MYR|USD)", "", value, flags=re.I)
    thousands = "," if decimal_mark == "." else "."
    value = value.replace(thousands, "").replace(decimal_mark, ".")
    try:
        number = Decimal(value)
    except InvalidOperation:
        return None
    return -number if negative else number


def parse_date(value, year_hint: int | None = None) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for pattern, order in (
        (r"^(\d{4})-(\d{1,2})-(\d{1,2})", "ymd"),
        (r"^(\d{1,2})[./](\d{1,2})[./](\d{4})$", "dmy"),
        (r"^(\d{1,2})[./](\d{1,2})[./](\d{2})$", "dmy2"),
    ):
        m = re.match(pattern, text)
        if m:
            a, b, c = (int(x) for x in m.groups())
            try:
                if order == "ymd":
                    return date(a, b, c)
                if order == "dmy":
                    return date(c, b, a)
                return date(2000 + c, b, a)
            except ValueError:
                return None
    m = re.match(r"^(\d{1,2})[-\s]([A-Za-z]{3})[A-Za-z]*$", text)
    if m and year_hint:
        month = MONTHS.get(m.group(2).lower())
        if month:
            try:
                return date(year_hint, month, int(m.group(1)))
            except ValueError:
                return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})$", text)
    if m and year_hint:
        try:
            return date(year_hint, int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def iso6346_check_digit(owner_serial: str) -> int:
    total = 0
    for i, ch in enumerate(owner_serial.upper()):
        number = ISO6346_VALUES[ch] if ch.isalpha() else int(ch)
        total += number * (2**i)
    return total % 11 % 10


def normalise_container(text: str) -> tuple[str, bool] | None:
    m = CONTAINER_RE.search(text or "")
    if not m:
        return None
    owner, serial, check = m.group(1).upper(), m.group(2), m.group(3)
    canonical = f"{owner}{serial}{check}"
    return canonical, iso6346_check_digit(owner + serial) == int(check)


def find_containers(text: str) -> list[str]:
    found = []
    for m in CONTAINER_RE.finditer(text or ""):
        canonical = f"{m.group(1).upper()}{m.group(2)}{m.group(3)}"
        if canonical not in found:
            found.append(canonical)
    return found


def find_references(text: str) -> dict[str, list[str]]:
    text = text or ""

    def unique(items):
        seen = []
        for item in items:
            if item not in seen:
                seen.append(item)
        return seen

    return {
        "jobs": unique(f"{a.upper()}{b}" for a, b in JOB_RE.findall(text)),
        "bls": unique(f"{a.upper()}{b}" for a, b in BL_RE.findall(text)),
        "containers": find_containers(text),
        "invoices": unique("-".join(parts) for parts in INVOICE_RE.findall(text)),
        "declarations": unique("/".join(parts) for parts in DECLARATION_RE.findall(text)),
        "permits": unique(PERMIT_RE.findall(text)),
        "delivery_orders": unique(DO_RE.findall(text)),
    }
