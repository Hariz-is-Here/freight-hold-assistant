import re
from pathlib import Path

from fha.readers.common import ReadResult, SetAside, Source, read_lines

FIELD_NAME = re.compile(r"[A-Z][A-Z0-9_]*")


def read_table(path: Path) -> ReadResult:
    lines, _ = read_lines(path)
    result = ReadResult()
    header = None
    for number, line in enumerate(lines, start=1):
        source = Source(path.name, line=number)
        if not line.strip():
            continue
        cells = line.split("\t")
        if header is None:
            if len(cells) > 1 and all(FIELD_NAME.fullmatch(c.strip()) for c in cells):
                header = [c.strip() for c in cells]
                result.set_aside.append(SetAside(source, "field names"))
            else:
                result.set_aside.append(SetAside(source, "title line"))
            continue
        if len(cells) != len(header):
            result.set_aside.append(SetAside(source, f"has {len(cells)} fields, expected {len(header)}"))
            continue
        row = {name: value.strip() for name, value in zip(header, cells)}
        row["_source"] = source
        result.rows.append(row)
    return result
