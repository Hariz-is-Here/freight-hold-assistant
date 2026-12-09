import csv
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from fha.privacy.patterns import IC_RE, valid_ic

DPI = 300
OCR_VERSION = 2
WEAK_WORDS = 20
ENOUGH_WORDS = 60
TITLES = [
    ("DO_HOLD", ("D/O RELEASE HOLD NOTICE", "RELEASE HOLD NOTICE")),
    ("BL", ("BILL OF LADING",)),
    ("INV", ("COMMERCIAL INVOICE",)),
    ("PL", ("PACKING LIST",)),
    ("K1", ("FORM K1",)),
    ("K2", ("FORM K2",)),
    ("DO", ("DELIVERY ORDER",)),
    ("PERMIT", ("PERMIT APPLICATION", "PERMIT / APPLICATION")),
]
MARKERS = [
    ("DO_HOLD", re.compile(r"HOLD\s+NOTICE|RELEASE\s+HOLD")),
    ("DO", re.compile(r"(?<!\w)[DL]\s?[/VYIGQ.]?\s?[O0QGC]?\.?\s+N[O0E][.,]?(?!\w)|(?<!\w)D[O0]\s?[S\d]\d{4,}|HAULIER\s*[:;\-]")),
    ("PL", re.compile(r"INVOICE\s+RE[FEP]|NET\s+KG\s+GROSS\s+KG")),
    ("INV", re.compile(r"INVOICE\s*N[O0DI]|INVOICE\s+\S{1,4}\s+DATE|INCOTERM|COUNTRY\s+OF\s+ORIGIN|UNIT\s+(?:PRICE|USD)|TOTAL\s*[({]\s*[A-Z]{3}\s*[)}]")),
    ("BL", re.compile(r"NOTIFY\s+PARTY|PORT\s+OF\s+(?:LOADING|DISCHARGE)|FREIGHT\s+TERMS|CONTAINER\s*[/{|]\s*SEAL")),
    ("K1", re.compile(r"(?<!\w)K[1lI]{1,2}\s?/\s?\d\d\s?/")),
    ("K2", re.compile(r"(?<!\w)K2\s?/\s?\d\d\s?/")),
    ("PERMIT", re.compile(r"PERMIT.{0,40}(?:APPLICANT|APPLICATION|AGENCY)", re.S)),
]
ID_WORDS = ("MYKAD", "KAD PENGENALAN", "IDENTITY CARD", "WARGANEGARA", "PENGENALAN")


@dataclass
class OcrPage:
    page: int
    rotation: int
    confidence: float
    words: int
    low_confidence_words: int
    kind: str
    id_card: bool
    face: bool
    text: str = ""
    method: str = "plain"


@dataclass
class OcrFile:
    file: str
    pages: list[OcrPage] = field(default_factory=list)
    error: str = ""


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _run(args: list[str], image: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(image)
        name = f.name
    try:
        done = subprocess.run(["tesseract", name, "stdout", *args], capture_output=True, timeout=180, check=False, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        return done.stdout.decode("utf-8", errors="replace")
    finally:
        Path(name).unlink(missing_ok=True)


def orientation(png: bytes) -> int:
    out = _run(["--psm", "0"], png)
    m = re.search(r"Rotate:\s*(\d+)", out)
    conf = re.search(r"Orientation confidence:\s*([\d.]+)", out)
    if not m or (conf and float(conf.group(1)) < 1.5):
        return 0
    return int(m.group(1))


def _rotate(img: np.ndarray, degrees: int) -> np.ndarray:
    turns = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return cv2.rotate(img, turns[degrees]) if degrees in turns else img


def _deskew(gray: np.ndarray) -> np.ndarray:
    inverted = cv2.bitwise_not(gray)
    _, thresh = cv2.threshold(inverted, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if len(coords) < 100:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    angle = -(90 + angle) if angle < -45 else -angle
    if angle > 45:
        angle -= 90
    if abs(angle) < 0.3 or abs(angle) > 15:
        return gray
    h, w = gray.shape
    matrix = cv2.getRotationMatrix2D((w // 2, h // 2), angle, 1.0)
    return cv2.warpAffine(gray, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _has_face(gray: np.ndarray) -> bool:
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    small = cv2.resize(gray, None, fx=0.5, fy=0.5)
    faces = cascade.detectMultiScale(small, scaleFactor=1.1, minNeighbors=6, minSize=(40, 40))
    return len(faces) > 0


def _title_kind(lines: list[str]) -> str:
    heads = [re.sub(r"[^A-Z0-9/ ]", "", line.upper()).strip() for line in lines[:15]]
    for plain in heads:
        for kind, titles in TITLES:
            if any(title in plain for title in titles):
                return kind
    for plain in heads[:8]:
        if len(plain) < 7:
            continue
        for kind, titles in TITLES:
            if kind in ("K1", "K2"):
                continue
            for title in titles:
                if SequenceMatcher(None, plain, title).ratio() >= 0.8:
                    return kind
                if len(plain) < len(title) and SequenceMatcher(None, plain, title[: len(plain)]).ratio() >= 0.85:
                    return kind
    return ""


def classify(text: str) -> tuple[str, bool]:
    upper = re.sub(r"[ \t]+", " ", text.upper())
    id_card = any(w in upper for w in ID_WORDS) or (sum(1 for m in IC_RE.finditer(text) if valid_ic(m)) > 0 and len(upper) < 600)
    if id_card:
        return "ID", True
    kind = _title_kind([line for line in upper.splitlines() if line.strip()])
    if kind:
        return kind, False
    for kind, marker in MARKERS:
        if marker.search(upper):
            return kind, False
    return "", False


def _stretch(gray: np.ndarray) -> np.ndarray:
    low, high = np.percentile(gray, (1, 99.5))
    if high - low < 1:
        return gray
    return np.clip((gray.astype(np.float32) - low) * 255.0 / (high - low), 0, 255).astype(np.uint8)


def _binarise(gray: np.ndarray) -> np.ndarray:
    big = cv2.resize(gray, None, fx=1.5, fy=1.5, interpolation=cv2.INTER_CUBIC)
    return cv2.adaptiveThreshold(cv2.medianBlur(big, 3), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)


def _wide(gray: np.ndarray) -> np.ndarray:
    big = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    return cv2.adaptiveThreshold(cv2.medianBlur(big, 3), 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 8)


def _contrast(gray: np.ndarray) -> np.ndarray:
    boosted = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
    big = cv2.resize(boosted, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    _, out = cv2.threshold(cv2.GaussianBlur(big, (3, 3), 0), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return out


CLEANUPS = (("cleaned", _binarise), ("wide", _wide), ("contrast", _contrast))


@dataclass
class _Reading:
    text: str
    confs: list[float]
    real: int
    rotation: int = 0
    method: str = "plain"


def _read(gray: np.ndarray) -> _Reading:
    ok, png = cv2.imencode(".png", gray)
    tsv = _run(["-l", "eng+msa", "--psm", "3", "tsv"], png.tobytes())
    rows = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    words = [r for r in rows if r.get("text", "").strip() and r.get("conf") not in (None, "", "-1")]
    lines, current, key = [], [], None
    for r in words:
        k = (r["block_num"], r["par_num"], r["line_num"])
        if k != key and current:
            lines.append(" ".join(current))
            current = []
        key = k
        current.append(r["text"])
    if current:
        lines.append(" ".join(current))
    confs = [float(r["conf"]) for r in words]
    real = sum(1 for r in words if float(r["conf"]) >= 75 and re.fullmatch(r"[A-Za-z]{3,}[.,:]?", r["text"].strip()))
    return _Reading("\n".join(lines), confs, real)


def _good(confs: list[float]) -> int:
    return sum(1 for c in confs if c >= 60)


def _best_cleanup(original: np.ndarray, first_rotation: int) -> _Reading:
    stretched = _stretch(original)
    best = _Reading("", [], -1)
    for method, cleanup in CLEANUPS:
        cleaned = cleanup(stretched)
        for degrees in dict.fromkeys([first_rotation, 0, 180, 90, 270]):
            reading = _read(_rotate(cleaned, degrees))
            reading.rotation, reading.method = degrees, method
            if reading.real > best.real:
                best = reading
        if best.real >= ENOUGH_WORDS:
            break
    return best


def ocr_page(pixmap_png: bytes) -> tuple[OcrPage, str]:
    data = np.frombuffer(pixmap_png, dtype=np.uint8)
    original = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    rotation = orientation(pixmap_png)
    gray = _deskew(_rotate(original, rotation))
    reading = _read(gray)
    reading.rotation = rotation
    if _good(reading.confs) < WEAK_WORDS:
        cleaned = _best_cleanup(original, rotation)
        if cleaned.real > reading.real:
            reading = cleaned
    kind, id_card = classify(reading.text)
    face = _has_face(gray)
    confs = reading.confs
    page = OcrPage(
        page=0,
        rotation=reading.rotation,
        confidence=round(sum(confs) / len(confs), 1) if confs else 0.0,
        words=len(confs),
        low_confidence_words=sum(1 for c in confs if c < 60),
        kind=kind,
        id_card=id_card or (face and kind == ""),
        face=face,
        method=reading.method,
    )
    return page, reading.text


def ocr_file(path: Path, max_pages: int = 10) -> OcrFile:
    result = OcrFile(path.name)
    try:
        with pymupdf.open(path) as pdf:
            for number in range(min(len(pdf), max_pages)):
                pix = pdf[number].get_pixmap(dpi=DPI)
                page, text = ocr_page(pix.tobytes("png"))
                page.page = number + 1
                page.text = "" if page.id_card else text
                result.pages.append(page)
    except Exception as exc:
        result.error = type(exc).__name__
    return result


def _weak(page: OcrPage) -> bool:
    return not page.id_card and page.words - page.low_confidence_words < WEAK_WORDS


def _from_cache(target: Path, path: Path) -> OcrFile | None:
    if not target.exists() or target.stat().st_mtime < path.stat().st_mtime:
        return None
    data = json.loads(target.read_text(encoding="utf-8"))
    found = OcrFile(data["file"], [OcrPage(**p) for p in data["pages"]], data.get("error", ""))
    if data.get("version", 1) == OCR_VERSION:
        return found
    if any(_weak(p) for p in found.pages):
        return None
    for page in found.pages:
        if not page.id_card:
            page.kind = classify(page.text)[0]
    _save(target, found)
    return found


def _save(target: Path, found: OcrFile) -> None:
    target.write_text(json.dumps({"version": OCR_VERSION, **asdict(found)}, ensure_ascii=False), encoding="utf-8")


def ocr_folder(folder: Path, cache: Path, limit: int | None = None, workers: int = 4) -> list[OcrFile]:
    cache.mkdir(parents=True, exist_ok=True)
    results = []
    paths = sorted(p for p in folder.glob("*.pdf") if p.name.lower().startswith("scan_"))
    todo = {}
    for path in paths[:limit]:
        target = cache / (path.stem + ".json")
        found = _from_cache(target, path)
        if found is None:
            todo[path] = target
        results.append(found or path)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for path, found in zip(todo, pool.map(ocr_file, todo)):
            _save(todo[path], found)
            results[results.index(path)] = found
    return results
