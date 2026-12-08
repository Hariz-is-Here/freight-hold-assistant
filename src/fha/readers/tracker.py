import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from fha.readers.common import ReadResult, SetAside, Source, find_containers, parse_date

ROLES = [
    ("status_remarks", lambda h: "status" in h and "remark" in h),
    ("job", lambda h: h.startswith("job")),
    ("party", lambda h: any(k in h for k in ("customer", "consignee", "shipper", "company"))),
    ("bl", lambda h: h in ("bl", "b/l", "b/l no", "booking/bl") or "b/l" in h or "booking" in h),
    ("containers", lambda h: any(k in h for k in ("cntr", "container", "ctnr")) or h.endswith("#")),
    ("cutoff", lambda h: "cut" in h),
    ("vessel_date", lambda h: any(k in h for k in ("eta", "etd", "arrival"))),
    ("status", lambda h: h == "status"),
    ("remarks", lambda h: any(k in h for k in ("remark", "notes", "note"))),
    ("contact", lambda h: "contact" in h),
    ("handler", lambda h: any(k in h for k in ("handler", "staff", "pic"))),
]


@dataclass
class TrackerRow:
    job_no: str
    party: str
    bl_no: str
    containers: list[str]
    vessel_date: date | None
    vessel_date_raw: str
    cutoff_raw: str
    status: str
    remarks: str
    handler: str
    contact: str
    source: Source
    extra: dict = field(default_factory=dict)


def _role(header: str) -> str | None:
    h = re.sub(r"\s+", " ", str(header or "").strip().lower()).rstrip(".")
    if not h:
        return None
    for role, test in ROLES:
        if test(h):
            return role
    return None


def _year_hint(sheet_title: str, default_year: int) -> int:
    m = re.search(r"\b(\d{2})\b", sheet_title)
    return 2000 + int(m.group(1)) if m else default_year


def _text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def read_tracker(path: Path, default_year: int) -> ReadResult:
    result = ReadResult()
    wb = load_workbook(path, data_only=True)
    try:
        for ws in wb.worksheets:
            year = _year_hint(ws.title, default_year)
            rows = list(ws.iter_rows(values_only=True))
            header_index = None
            for i, row in enumerate(rows[:8]):
                if any(_text(c).lower().startswith("job") for c in row):
                    header_index = i
                    break
            if header_index is None:
                result.set_aside.append(SetAside(Source(path.name, sheet=ws.title), "no header row found"))
                continue
            header = rows[header_index]
            roles = {}
            for col, name in enumerate(header):
                role = _role(name)
                if role and role not in roles:
                    roles[role] = col
            unnamed = [col for col, name in enumerate(header) if _role(name) is None and _text(name)]
            if "handler" not in roles and unnamed:
                roles["handler"] = unnamed[-1]
            for i in range(header_index):
                result.set_aside.append(SetAside(Source(path.name, sheet=ws.title, line=i + 1), "sheet title"))
            for i, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
                source = Source(path.name, sheet=ws.title, line=i)

                def get(role):
                    col = roles.get(role)
                    return row[col] if col is not None and col < len(row) else None

                job = _text(get("job")).upper()
                if not re.fullmatch(r"(IM|EX)\d{6}", job):
                    if any(_text(c) for c in row):
                        result.set_aside.append(SetAside(source, "no job number"))
                    continue
                status, remarks = _text(get("status")), _text(get("remarks"))
                if "status_remarks" in roles:
                    combined = _text(get("status_remarks"))
                    status, _, remarks = combined.partition(" - ")
                    status = status.strip()
                    remarks = remarks.strip()
                raw_date = get("vessel_date")
                result.rows.append(
                    TrackerRow(
                        job_no=job,
                        party=_text(get("party")),
                        bl_no=_text(get("bl")).upper(),
                        containers=find_containers(_text(get("containers"))),
                        vessel_date=parse_date(raw_date, year_hint=year),
                        vessel_date_raw=_text(raw_date),
                        cutoff_raw=_text(get("cutoff")),
                        status=status,
                        remarks=remarks,
                        handler=_text(get("handler")),
                        contact=_text(get("contact")),
                        source=source,
                    )
                )
    finally:
        wb.close()
    return result
