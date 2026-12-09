import csv
import re
import statistics
from collections import Counter, defaultdict
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pymupdf as fitz
from openpyxl import load_workbook

COMMON = frozenset(
    """
    a an the and or of to in on at by for from with without as is are was were be been being this that these those
    it its we our us you your they their he she his her i me my not no yes all any each per via if then than so but
    do does did done has have had will would shall should can could may might must please kindly thank thanks dear
    regards best sincerely hi hello re fw fwd attn attention subject date sent cc bcc page pages total subtotal
    sub grand amount qty quantity unit units pcs pkgs packages package carton cartons ctns pallet pallets weight
    gross net kg kgs mt cbm volume measurement description goods cargo item items no number nos ref reference
    job jobs container containers cntr ctr bl b l bill lading house master hbl mbl invoice commercial packing list
    declaration customs kastam permit permits approval approved pending rejected query queried queries hold held
    release released releasing delivery order do vessel voyage voy eta etd ata atd arrival departure discharge
    discharged loading loaded load port pol pod klang westport northport terminal terminals gate in out empty full
    return returned pickup demurrage detention dd free time days day tariff rate rates charge charges charged
    fee fees duty duties tax sst payment paid unpaid pay import export imports exports fcl lcl gp hc dry reefer
    hs code codes status remarks remark note notes comment comments update updated customer customers consignee
    consignor shipper notify party parties carrier carriers line shipping agent forwarder haulier hauler trucking
    transport truck supplier internal operations ops sales team staff supervisor manager admin officer
    inspection exam examination physical valuation classification tariffs mismatch mismatches document documents
    docs copy copies scan scanned original telex surrender seal seals type size teu vgm cutoff cut off rolled
    signature signed sign stamp chop driver drivers vehicle lorry prime mover collected collection received
    roll rolling shortage congestion delay delayed delays late early schedule scheduled booking booked confirm
    confirmed confirmation cancel cancelled closing closed open case cases procedure procedures policy policies
    version section step steps responsibility responsible fault account billing bill billed credit debit note
    country origin destination malaysia sdn bhd berhad enterprise trading company co ltd pte inc corp plc
    address tel phone fax email mobile hp contact name names id ic passport mykad kad pengenalan signature stamp
    chop signed sign authorised authorized
    yang dan untuk dengan di ke dari pada ini itu adalah akan sudah belum tidak ya boleh sila terima kasih
    tuan puan encik cik dato datuk sdr kontena barang lewat tunggu menunggu bayaran bayar caj hari tarikh
    pelabuhan kapal penghantaran pelepasan dokumen salinan lulus diluluskan semakan pemeriksaan pertanyaan
    status maklumat mohon segera hantar dihantar terima diterima masalah sebab kerana punca jawapan balas
    january february march april may june july august september october november december
    jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday
    usd myr rm sgd eur cny
    """.split()
)

EMAIL_RE = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
URL_RE = re.compile(r"https?://\S+")
TOKEN_RE = re.compile(r"[A-Za-zÀ-ɏ]+|\d+|\s+|.", re.S)
WORD_RE = re.compile(r"[A-Za-zÀ-ɏ]+")

PERSONAL_COLUMNS: dict[str, list[str]] = {
    "SE16_PTYMST.txt": ["NAME", "ADDR", "CONTACT"],
    "telegram_contacts.csv": ["company", "contact_name"],
}


PHONE_RE = re.compile(r"\+?\d{1,3}[\s-]?\d{1,3}[\s-]\d{3,4}[\s-]?\d{4}")
IC_RE = re.compile(r"(?<!\d)\d{6}-?\d{2}-?\d{4}(?!\d)")


class Veil:
    def __init__(self, vocab=COMMON, codes=frozenset(), known=frozenset(), lowercase_seen=None, keep_digits=False):
        self.vocab = vocab
        self.codes = codes
        self.known = known
        self.lowercase_seen = lowercase_seen
        self.keep_digits = keep_digits

    def word(self, token: str) -> str:
        low = token.lower()
        if low in self.known:
            return "[P]"
        if low in self.vocab:
            return token
        if token in self.codes:
            return token
        if self.lowercase_seen is not None and (token.islower() or low in self.lowercase_seen):
            return token
        return "".join("A" if c.isupper() else "a" for c in token)

    def __call__(self, text) -> str:
        if text is None:
            return ""
        text = str(text)
        text = URL_RE.sub("[URL]", text)
        text = EMAIL_RE.sub("[EMAIL]", text)
        if self.keep_digits:
            text = IC_RE.sub("[ID_NUMBER]", text)
            text = PHONE_RE.sub("[PHONE]", text)
        out = []
        for token in TOKEN_RE.findall(text):
            if token.isdigit():
                out.append(token if self.keep_digits else "9" * len(token))
            elif WORD_RE.fullmatch(token):
                out.append(self.word(token))
            else:
                out.append(token)
        return "".join(out)


def is_heading(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    return bool(letters) and not re.search(r"\d|@", line) and all(c.isupper() for c in letters)


def show(veil, line: str) -> str:
    return line if is_heading(line) else veil(line)


def is_field_name(cell: str) -> bool:
    cell = cell.strip()
    return 0 < len(cell) <= 40 and "@" not in cell and not re.search(r"\d{3,}", cell)


def shape(value) -> str:
    if value is None:
        return "<none>"
    text = str(value)
    if text == "":
        return "<empty>"
    return re.sub(r"[A-Za-zÀ-ɏ]", lambda m: "A" if m.group().isupper() else "a", re.sub(r"\d", "9", text))


def read_text(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace"), "latin-1"


def guess_delimiter(lines: list[str]) -> str | None:
    sample = [line for line in lines[:200] if line.strip()]
    if not sample:
        return None
    best, best_score = None, 0.0
    for delim in ("\t", ";", ",", "|"):
        counts = [line.count(delim) for line in sample]
        if not any(counts):
            continue
        mode = Counter(counts).most_common(1)[0]
        score = mode[1] / len(counts) * min(mode[0], 10)
        if mode[0] > 0 and score > best_score:
            best, best_score = delim, score
    return best


def iter_files(data_dir: Path):
    for root in ("exports", "company_files"):
        base = data_dir / root
        if base.exists():
            yield from sorted(p for p in base.rglob("*") if p.is_file())


def email_text(path: Path) -> tuple[dict, str]:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    headers = {k: str(v) for k, v in message.items()}
    body = message.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body is not None else ""
    return headers, text


def pdf_text(path: Path, max_pages: int = 50) -> list[str]:
    with fitz.open(path) as doc:
        return [doc[i].get_text("text") for i in range(min(len(doc), max_pages))]


def all_texts(data_dir: Path):
    for path in iter_files(data_dir):
        suffix = path.suffix.lower()
        try:
            if suffix in (".csv", ".txt"):
                yield path, read_text(path)[0]
            elif suffix == ".eml":
                headers, body = email_text(path)
                yield path, "\n".join(headers.values()) + "\n" + body
            elif suffix == ".pdf":
                yield path, "\n".join(pdf_text(path))
            elif suffix == ".xlsx":
                wb = load_workbook(path, read_only=True, data_only=True)
                parts = []
                for ws in wb.worksheets:
                    for row in ws.iter_rows(values_only=True):
                        parts.append(" ".join(str(v) for v in row if v is not None))
                wb.close()
                yield path, "\n".join(parts)
        except Exception as exc:
            yield path, f"<unreadable {type(exc).__name__}>"


def known_personal_values(data_dir: Path) -> frozenset:
    words = set()
    for name, columns in PERSONAL_COLUMNS.items():
        matches = list(data_dir.rglob(name))
        for path in matches:
            text, _ = read_text(path)
            lines = text.splitlines()
            delim = guess_delimiter(lines) or ","
            reader = csv.reader(lines, delimiter=delim)
            header = None
            for row in reader:
                cells = [c.strip() for c in row]
                if header is None:
                    if set(columns) & set(cells):
                        header = cells
                    continue
                for column in columns:
                    if column in header:
                        index = header.index(column)
                        if index < len(cells):
                            value = EMAIL_RE.sub(" ", cells[index])
                            words.update(w.lower() for w in WORD_RE.findall(value) if len(w) >= 3 and w.lower() not in COMMON)
    return frozenset(words)


def lowercase_words(data_dir: Path, known: frozenset) -> frozenset:
    seen = set()
    for _, text in all_texts(data_dir):
        text = EMAIL_RE.sub(" ", URL_RE.sub(" ", text))
        seen.update(w for w in WORD_RE.findall(text) if w.islower())
    return frozenset(seen - known)


def profile_reference(data_dir: Path, out_dir: Path) -> Path:
    known = known_personal_values(data_dir)
    vocab, codes = discover(data_dir, known)
    veil = Veil(vocab=vocab, codes=codes, known=known, lowercase_seen=lowercase_words(data_dir, known), keep_digits=True)
    out = ["Company reference documents in the lenient view: digits and ordinary words kept, names, phones, emails and IDs masked.", ""]
    for path in iter_files(data_dir):
        rel = path.relative_to(data_dir).as_posix()
        is_reference = rel.startswith("company_files/procedures/") or rel.startswith("exports/REF_") or rel.endswith("CASE_INDEX.csv")
        if not is_reference:
            continue
        out.append(f"######## {rel}")
        if path.suffix.lower() == ".pdf":
            for n, text in enumerate(pdf_text(path), start=1):
                out.append(f"[page {n}]")
                out += [veil(line) for line in text.splitlines() if "training exercise" not in line]
        elif rel.endswith("CASE_INDEX.csv"):
            continue
        else:
            out += [veil(line) for line in read_text(path)[0].splitlines()]
        out.append("")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "reference.lenient.txt"
    target.write_text("\n".join(out), encoding="utf-8")
    return target


def discover(data_dir: Path, known: frozenset) -> tuple[frozenset, frozenset]:
    lower_files = defaultdict(set)
    upper_count = Counter()
    title_seen = set()
    for path, text in all_texts(data_dir):
        text = EMAIL_RE.sub(" ", URL_RE.sub(" ", text))
        for word in WORD_RE.findall(text):
            if word.islower() and len(word) >= 2:
                lower_files[word].add(path)
            elif word.isupper() and 2 <= len(word) <= 5:
                upper_count[word] += 1
            elif word[:1].isupper() and word[1:].islower():
                title_seen.add(word)
    vocab = set(COMMON)
    vocab.update(w for w, files in lower_files.items() if len(files) >= 5 and w not in known)
    codes = {
        w
        for w, n in upper_count.items()
        if n >= 10 and w.title() not in title_seen and w.lower() not in known
    }
    return frozenset(vocab - known), frozenset(codes)


def profile_headers(data_dir: Path, out_dir: Path) -> Path:
    veil = Veil()
    lines_out = [f"Header profile of {data_dir.name}. Field names are shown as written; anything else is veiled.", ""]
    for path in iter_files(data_dir):
        if path.suffix.lower() not in (".csv", ".txt"):
            continue
        text, encoding = read_text(path)
        lines = text.splitlines()
        delim = guess_delimiter(lines)
        rel = path.relative_to(data_dir).as_posix()
        lines_out.append(f"== {rel}  encoding={encoding} lines={len(lines)} delimiter={delim!r}")
        first = next((line for line in lines if line.strip()), "")
        looks_like_header = delim and first.count(delim) >= 1 and all(is_field_name(c) for c in first.split(delim))
        if looks_like_header and not rel.startswith("exports/LEGACY_"):
            lines_out.append("   header: " + " | ".join(c.strip() for c in first.split(delim)))
        else:
            for line in lines[:15]:
                lines_out.append("   " + show(veil, line))
        lines_out.append("")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "headers.txt"
    target.write_text("\n".join(lines_out), encoding="utf-8")
    return target


def _delimited(path: Path, rel: str, veil: Veil) -> list[str]:
    text, encoding = read_text(path)
    lines = text.splitlines()
    delim = guess_delimiter(lines)
    out = [f"== {rel}", f"encoding={encoding} lines={len(lines)} delimiter={delim!r}"]
    widths = Counter(line.count(delim) + 1 for line in lines if delim and line.strip())
    if widths:
        out.append("fields per line: " + ", ".join(f"{k}:{v}" for k, v in sorted(widths.items())))
    out.append("-- first 40 lines")
    out += ["   " + show(veil, line) for line in lines[:40]]
    repeated = Counter(line.strip() for line in lines if line.strip())
    rep = [(line, n) for line, n in repeated.items() if n >= 3]
    if rep:
        out.append("-- lines repeated 3 or more times")
        out += [f"   x{n}  {show(veil, line)}" for line, n in sorted(rep, key=lambda x: -x[1])[:25]]
    shapes = Counter(shape(line.strip()) for line in lines if line.strip())
    out.append(f"-- distinct line shapes: {len(shapes)}")
    if delim:
        rows = list(csv.reader(lines, delimiter=delim))
        width = widths.most_common(1)[0][0] if widths else 0
        body = [r for r in rows if len(r) == width]
        if body:
            header = body[0]
            first = next((line for line in lines if line.strip()), "")
            header_ok = (
                not rel.startswith("exports/LEGACY_")
                and [c.strip() for c in first.split(delim)] == [c.strip() for c in header]
                and all(is_field_name(c) for c in header)
            )
            out.append(f"-- columns (rows with {width} fields: {len(body)}, header shown as written: {header_ok})")
            for i in range(width):
                values = [r[i].strip() for r in body[1:]]
                distinct = Counter(values)
                kinds = Counter(shape(v) for v in values).most_common(6)
                name = header[i].strip() if header_ok else veil(header[i])
                line = f"   [{i}] {name}: distinct={len(distinct)} empty={distinct.get('', 0)} shapes=" + "; ".join(
                    f"{s} x{n}" for s, n in kinds
                )
                out.append(line)
                if 0 < len(distinct) <= 15 and len(values) >= 10:
                    out.append("        values: " + "; ".join(f"{veil(v)} x{n}" for v, n in distinct.most_common(15)))
    return out


def _workbook(path: Path, rel: str, veil: Veil) -> list[str]:
    out = [f"== {rel}"]
    wb = load_workbook(path, data_only=False)
    for ws in wb.worksheets:
        out.append(f"-- sheet {veil(ws.title)!r} dims={ws.dimensions} max_row={ws.max_row} max_col={ws.max_column}")
        if ws.merged_cells.ranges:
            out.append("   merged: " + ", ".join(str(r) for r in list(ws.merged_cells.ranges)[:20]))
        formulas = 0
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    formulas += 1
        out.append(f"   formula cells: {formulas}")
        for r, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if r > 30:
                break
            cells = [veil(v) if not isinstance(v, (int, float)) else shape(v) for v in row]
            out.append(f"   r{r}: " + " | ".join(cells))
        for c in range(1, min(ws.max_column, 30) + 1):
            values = [ws.cell(row=r, column=c).value for r in range(1, ws.max_row + 1)]
            kinds = Counter(f"{type(v).__name__}:{shape(v)}" for v in values if v is not None).most_common(5)
            out.append(f"   col{c}: filled={sum(v is not None for v in values)} " + "; ".join(f"{s} x{n}" for s, n in kinds))
    wb.close()
    return out


def _emails(paths: list[Path], veil: Veil, samples: int = 10) -> list[str]:
    out = [f"== emails: {len(paths)} files"]
    header_keys = Counter()
    from_domains = Counter()
    subjects = Counter()
    content_types = Counter()
    lengths = []
    for path in paths:
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        header_keys.update(message.keys())
        sender = str(message.get("From", ""))
        domain = sender.split("@")[-1].strip(" >").lower() if "@" in sender else "<none>"
        from_domains[veil(domain)] += 1
        subjects[veil(str(message.get("Subject", "")))] += 1
        content_types[message.get_content_type()] += 1
        _, body = email_text(path)
        lengths.append(len(body))
    out.append("header keys: " + ", ".join(f"{k} x{n}" for k, n in header_keys.most_common()))
    out.append("content types: " + ", ".join(f"{k} x{n}" for k, n in content_types.most_common()))
    out.append(f"body length: min={min(lengths)} median={statistics.median(lengths)} max={max(lengths)}")
    out.append("-- sender domains")
    out += [f"   {d} x{n}" for d, n in from_domains.most_common(60)]
    out.append("-- subjects (top 60 veiled patterns)")
    out += [f"   x{n}  {s}" for s, n in subjects.most_common(60)]
    step = max(1, len(paths) // samples)
    for path in paths[::step][:samples]:
        headers, body = email_text(path)
        out.append(f"-- sample {path.name}")
        for key in ("From", "To", "Cc", "Date", "Subject"):
            if key in headers:
                out.append(f"   {key}: {veil(headers[key])}")
        out += ["   | " + veil(line) for line in body.splitlines()]
    return out


def _pdfs(paths: list[Path], data_dir: Path, veil: Veil) -> list[str]:
    groups = defaultdict(list)
    for path in paths:
        prefix = re.split(r"[_-]", path.stem)[0]
        groups[(path.parent.name, prefix)].append(path)
    out = []
    for (folder, prefix), items in sorted(groups.items()):
        pages, chars, images, rotations = [], [], [], Counter()
        for path in items:
            with fitz.open(path) as doc:
                pages.append(len(doc))
                chars.append(sum(len(p.get_text("text")) for p in doc))
                images.append(sum(len(p.get_images()) for p in doc))
                rotations.update(p.rotation for p in doc)
        out.append(
            f"== {folder}/{prefix}*: {len(items)} files, pages min/median/max={min(pages)}/{statistics.median(pages)}/{max(pages)}, "
            f"text chars median={statistics.median(chars)}, files with no text={sum(c < 20 for c in chars)}, "
            f"images median={statistics.median(images)}, page rotations={dict(rotations)}"
        )
        sample = items[0]
        texts = pdf_text(sample, max_pages=3)
        if sum(len(t) for t in texts) >= 20:
            out.append(f"-- sample {sample.relative_to(data_dir).as_posix()} (first pages, veiled)")
            for n, text in enumerate(texts, start=1):
                out.append(f"   [page {n}]")
                out += ["   | " + veil(line) for line in text.splitlines()]
    return out


def profile_full(data_dir: Path, out_dir: Path) -> list[Path]:
    known = known_personal_values(data_dir)
    vocab, codes = discover(data_dir, known)
    veil = Veil(vocab=vocab, codes=codes, known=known)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    summary = [
        f"Full profile of {data_dir.name}",
        f"known personal words masked as [P]: {len(known)}",
        f"vocabulary shown as written: {len(vocab)} words",
        f"codes shown as written ({len(codes)}): " + " ".join(sorted(codes)),
        "",
    ]
    files = list(iter_files(data_dir))
    by_suffix = Counter(p.suffix.lower() for p in files)
    summary.append("files: " + ", ".join(f"{k} x{v}" for k, v in by_suffix.most_common()))
    for path in files:
        rel = path.relative_to(data_dir).as_posix()
        suffix = path.suffix.lower()
        try:
            if suffix in (".csv", ".txt"):
                lines = _delimited(path, rel, veil)
            elif suffix == ".xlsx":
                lines = _workbook(path, rel, veil)
            else:
                continue
        except Exception as exc:
            lines = [f"== {rel}", f"failed: {type(exc).__name__}"]
        target = out_dir / (path.stem + ".profile.txt")
        target.write_text("\n".join(lines), encoding="utf-8")
        written.append(target)
    emails = [p for p in files if p.suffix.lower() == ".eml"]
    if emails:
        target = out_dir / "emails.profile.txt"
        target.write_text("\n".join(_emails(emails, veil)), encoding="utf-8")
        written.append(target)
    pdfs = [p for p in files if p.suffix.lower() == ".pdf"]
    if pdfs:
        target = out_dir / "pdfs.profile.txt"
        target.write_text("\n".join(_pdfs(pdfs, data_dir, veil)), encoding="utf-8")
        written.append(target)
    target = out_dir / "summary.txt"
    target.write_text("\n".join(summary), encoding="utf-8")
    written.insert(0, target)
    return written
