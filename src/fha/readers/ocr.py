import csv
import io
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from fha.privacy.patterns import IC_RE, valid_ic

DPI = 300
TITLE_WORDS = [
    ("BL", ("BILL OF LADING",)),
    ("INV", ("COMMERCIAL INVOICE",)),
    ("PL", ("PACKING LIST",)),
    ("K1", ("FORM K1",)),
    ("K2", ("FORM K2",)),
    ("DO", ("DELIVERY ORDER",)),
    ("PERMIT", ("PERMIT APPLICATION", "PERMIT / APPLICATION")),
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
        done = subprocess.run(["tesseract", name, "stdout", *args], capture_output=True, timeout=180, check=False)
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


def classify(text: str) -> tuple[str, bool]:
    upper = re.sub(r"\s+", " ", text.upper())
    head = upper[:400]
    id_card = any(w in upper for w in ID_WORDS) or (sum(1 for m in IC_RE.finditer(text) if valid_ic(m)) > 0 and len(upper) < 600)
    if id_card:
        return "ID", True
    for kind, words in TITLE_WORDS:
        if any(w in head for w in words):
            return kind, False
    return "", False


def ocr_page(pixmap_png: bytes) -> tuple[OcrPage, str]:
    data = np.frombuffer(pixmap_png, dtype=np.uint8)
    gray = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    rotation = orientation(pixmap_png)
    gray = _rotate(gray, rotation)
    gray = _deskew(gray)
    ok, png = cv2.imencode(".png", gray)
    tsv = _run(["-l", "eng+msa", "--psm", "3", "tsv"], png.tobytes())
    rows = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    words = [r for r in rows if r.get("text", "").strip() and r.get("conf") not in (None, "", "-1")]
    confs = [float(r["conf"]) for r in words]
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
    text = "\n".join(lines)
    kind, id_card = classify(text)
    face = _has_face(gray)
    page = OcrPage(
        page=0,
        rotation=rotation,
        confidence=round(sum(confs) / len(confs), 1) if confs else 0.0,
        words=len(words),
        low_confidence_words=sum(1 for c in confs if c < 60),
        kind=kind,
        id_card=id_card or (face and kind == ""),
        face=face,
    )
    return page, text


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


def ocr_folder(folder: Path, cache: Path, limit: int | None = None) -> list[OcrFile]:
    cache.mkdir(parents=True, exist_ok=True)
    results = []
    paths = sorted(p for p in folder.glob("*.pdf") if p.name.lower().startswith("scan_"))
    for path in paths[:limit]:
        target = cache / (path.stem + ".json")
        if target.exists() and target.stat().st_mtime >= path.stat().st_mtime:
            data = json.loads(target.read_text(encoding="utf-8"))
            results.append(OcrFile(data["file"], [OcrPage(**p) for p in data["pages"]], data.get("error", "")))
            continue
        found = ocr_file(path)
        target.write_text(json.dumps(asdict(found), ensure_ascii=False), encoding="utf-8")
        results.append(found)
    return results
