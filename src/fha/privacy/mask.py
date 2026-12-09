import re
from collections import Counter
from dataclasses import dataclass, field, replace

from fha.privacy import patterns as p
from fha.privacy.local_names import NamesUnavailable
from fha.profiling import COMMON as _COMMON
from fha.privacy.vault import TOKEN_RE, Vault, normalise

PATRONYMIC = re.compile(r"\s+(?:bin|binti|bt\.?|b\.|a/l|a/p|al|ap|s/o|d/o)\s+", re.I)
COMPANY_SUFFIX = re.compile(
    r"[\s,]+(?:sdn\.?\s*bhd\.?|bhd\.?|berhad|enterprises?|co\.?,?\s*ltd\.?|company\s+limited|pte\.?\s*ltd\.?|pvt\.?\s*ltd\.?|ltd\.?|gmbh|llc|inc\.?|\(m\))\s*$",
    re.I,
)
HONORIFIC_PREFIX = re.compile(rf"^(?:{p.HONORIFICS})\s+", re.I)
SPECIAL = {"PARTY", "PERSON", "ADDRESS"}
DIGIT_RUN = re.compile(p.NOT_BEFORE + r"\+?\d[\d \t-]{4,16}\d" + p.NOT_AFTER)


@dataclass
class Span:
    start: int
    end: int
    kind: str
    value: str
    layer: str
    token: str = ""


@dataclass
class Masked:
    text: str
    counts: Counter = field(default_factory=Counter)


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:['\-][^\W_]+)*|/|&|@", value)


def _fragment(value: str) -> str:
    return r"[\s.,'\-]{0,3}".join(re.escape(w) for w in _words(value))


def variants(kind: str, value: str, vocabulary: frozenset[str]) -> set[str]:
    value = re.sub(r"\s+", " ", value.strip())
    found = {value}
    if kind == "PARTY":
        core = value
        while True:
            stripped = COMPANY_SUFFIX.sub("", core).strip(" ,.")
            if stripped == core:
                break
            core = stripped
        core_words = _words(core)
        if core != value and (len(core_words) >= 2 or (len(core) >= 5 and core.lower() not in vocabulary)):
            found.add(core)
    elif kind == "PERSON":
        name = HONORIFIC_PREFIX.sub("", value)
        found.add(name)
        given = PATRONYMIC.split(name)[0].strip()
        if given != name and given:
            found.add(given)
        parts = given.split()
        if len(parts) >= 3:
            found.add(" ".join(parts[1:]))
            found.add(" ".join(parts[:2]))
        for word in _words(name):
            if len(word) >= 3 and word.lower() not in vocabulary and word.lower() not in ("bin", "binti"):
                found.add(word)
    elif kind == "ADDRESS":
        parts = [x.strip() for x in value.split(",") if x.strip()]
        if len(parts) >= 3:
            found.add(", ".join(parts[:2]))
    return {v for v in found if v and len(v) >= 3}


class Masker:
    def __init__(self, vault: Vault, vocabulary: frozenset[str] = frozenset(), learn: bool = True, names=None):
        self.vault = vault
        self.vocabulary = frozenset(w.lower() for w in vocabulary) | p.ORG_WORDS | _COMMON
        self.learn = learn
        self.names = names
        self._built_for = None

    def _build(self) -> None:
        entries = self.vault.entries()
        if self._built_for == len(entries):
            return
        owners: dict[str, set[str]] = {}
        kinds: dict[str, str] = {}
        for entry in entries:
            if entry.kind not in SPECIAL:
                continue
            for v in variants(entry.kind, entry.value, self.vocabulary):
                key = v.casefold()
                owners.setdefault(key, set()).add(entry.token)
                kinds.setdefault(key, entry.kind)
        multi = sorted((k for k in owners if len(_words(k)) > 1), key=len, reverse=True)
        single = sorted((k for k in owners if len(_words(k)) == 1), key=len, reverse=True)
        self._owners = owners
        self._kinds = kinds
        self._multi_re = re.compile(r"(?<!\w)(?:" + "|".join(_fragment(k) for k in multi) + r")(?!\w)", re.I) if multi else None
        if single:
            forms = set()
            for k in single:
                forms.add(re.escape(k.title()))
                forms.add(re.escape(k.upper()))
            self._single_re = re.compile(r"(?<![\w@.])(?:" + "|".join(sorted(forms, key=len, reverse=True)) + r")(?![\w@])")
        else:
            self._single_re = None
        self._normal_to_key = {re.sub(r"[\W_]+", "", k): k for k in owners}
        self._digits = {}
        for entry in entries:
            if entry.kind in ("PHONE", "CHAT"):
                digits = normalise(entry.kind, entry.value)
                if len(digits) >= 6:
                    self._digits.setdefault(digits, (entry.kind, entry.token))
        self._built_for = len(entries)

    def _known_token(self, text: str) -> tuple[str, str]:
        key = self._normal_to_key.get(re.sub(r"[\W_]+", "", text.casefold()))
        if key is None:
            return "PERSON", "[NAME]"
        tokens = self._owners[key]
        if len(tokens) == 1:
            return self._kinds[key], next(iter(tokens))
        kinds = {t.split("_")[0].strip("[") for t in tokens}
        return self._kinds[key], "[NAME]" if kinds == {"PERSON"} else "[PARTY]" if kinds == {"PARTY"} else "[NAME]"

    def find(self, text: str, noisy: bool = False) -> list[Span]:
        self._build()
        spans: list[Span] = []
        protected = [(m.start(), m.end()) for m in TOKEN_RE.finditer(text)]
        for m in p.IC_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), "ID_NUMBER", m.group(0), "pattern", "[ID_NUMBER]"))
        for m in p.ID_LABEL_RE.finditer(text):
            spans.append(Span(m.start("value"), m.end("value"), "ID_NUMBER", m.group("value"), "pattern", "[ID_NUMBER]"))
        if noisy:
            for regex, kind in ((p.PHONE_LABEL_RE, "PHONE"), (p.BANK_LABEL_RE, "ACCOUNT_NO")):
                for m in regex.finditer(text):
                    spans.append(Span(m.start("value"), m.end("value"), kind, m.group("value"), "pattern", "[PHONE]" if kind == "PHONE" else "[ACCOUNT_NO]"))
            for regex in (p.PLUS_PHONE_RE, p.LOCAL_PHONE_RE):
                for m in regex.finditer(text):
                    spans.append(Span(m.start(), m.end(), "PHONE", m.group(0), "pattern", "[PHONE]"))
            for m in p.NOISY_IC_RE.finditer(text):
                spans.append(Span(m.start(), m.end(), "ID_NUMBER", m.group(0), "pattern", "[ID_NUMBER]"))
            for m in p.LONG_NUMBER_RE.finditer(text):
                spans.append(Span(m.start(), m.end(), "NUMBER", m.group(0), "pattern", "[NUMBER]"))
        for m in p.PASSPORT_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), "ID_NUMBER", m.group(0), "pattern", "[ID_NUMBER]"))
        for regex, kind in ((p.ACCOUNT_RE, "ACCOUNT_NO"), (p.VEHICLE_RE, "VEHICLE_NO")):
            for m in regex.finditer(text):
                spans.append(Span(m.start("value"), m.end("value"), kind, m.group("value"), "pattern", f"[{kind}]"))
        for m in p.EMAIL_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), "EMAIL", m.group(0), "pattern"))
        for regex in p.PHONE_RES:
            for m in regex.finditer(text):
                spans.append(Span(m.start(), m.end(), "PHONE", m.group(0), "pattern"))
        if self._multi_re:
            for m in self._multi_re.finditer(text):
                kind, token = self._known_token(m.group(0))
                spans.append(Span(m.start(), m.end(), kind, m.group(0), "known", token))
        if self._single_re:
            for m in self._single_re.finditer(text):
                kind, token = self._known_token(m.group(0))
                spans.append(Span(m.start(), m.end(), kind, m.group(0), "known", token))
        for m in DIGIT_RUN.finditer(text):
            for kind in ("PHONE", "CHAT"):
                hit = self._digits.get(normalise(kind, m.group(0)))
                if hit:
                    spans.append(Span(m.start(), m.end(), hit[0], m.group(0), "known", hit[1]))
                    break
        for m in p.ADDRESS_RE.finditer(text):
            spans.append(Span(m.start(), m.end(), "ADDRESS", m.group(0), "pattern"))
        for regex in (p.HONORIFIC_RE, p.GREETING_RE, p.LABEL_RE, *p.PATRONYMIC_RES):
            for m in regex.finditer(text):
                self._name_span(spans, text, m.start("name"), m.group("name"), "rule")
        for m in p.SIGNOFF_RE.finditer(text):
            same = m.group("same").strip()
            if same:
                self._name_span(spans, text, m.start("same"), _first_segment(same), "rule")
                continue
            rest = text[m.end():]
            line_match = re.search(r"[^\n]*\S[^\n]*", rest)
            if line_match and rest[: line_match.start()].count("\n") <= 2:
                line = line_match.group(0)
                segment = _first_segment(line.strip())
                self._name_span(spans, text, m.end() + line_match.start() + line.index(segment), segment, "rule")
        return _resolve(spans, protected)

    def _name_span(self, spans: list[Span], text: str, start: int, name: str, layer: str) -> None:
        name = re.sub(r"[\s,.:;!]+$", "", name)
        name = re.split(r"\s+(?:from|of|at|dari|daripada|here|di)\s+", name)[0]
        if not p.looks_like_person(name, self.vocabulary):
            return
        spans.append(Span(start, start + len(name), "PERSON", name, layer))

    def candidates(self, masked_text: str) -> list[str]:
        lines = []
        for line in masked_text.splitlines():
            plain = TOKEN_RE.sub(" ", re.sub(r"\[[A-Z_]+\]", " ", line))
            words = re.findall(r"(?<![\w@./-])[A-Z][A-Za-z'\-]+(?![\w@])", plain)
            if any(w.lower() not in self.vocabulary and not (w.isupper() and len(w) <= 3) for w in words):
                lines.append(line.strip())
        return list(dict.fromkeys(lines))

    def mask(self, text: str, origin: str = "text", noisy: bool = False) -> Masked:
        result = self._mask_once(text, origin, noisy)
        if self.names is None or not result.text:
            return result
        lines = self.candidates(result.text)
        if not lines:
            return result
        try:
            found = self.names.find_in_lines(lines)
        except NamesUnavailable:
            return self._strict(result)
        added = False
        joined = TOKEN_RE.sub(" ", "\n".join(lines))
        for name in dict.fromkeys(found):
            if name in joined and not TOKEN_RE.search(name) and p.looks_like_person(name, self.vocabulary):
                self.vault.add("PERSON", name, f"local model, {origin}")
                added = True
        if added:
            result = self._mask_once(text, origin, noisy)
            result.counts["PERSON by local model"] += 1
        return result

    def _strict(self, result: Masked) -> Masked:
        def hide(m: re.Match) -> str:
            word = m.group(0)
            if word.lower() in self.vocabulary or (word.isupper() and len(word) <= 3):
                return word
            result.counts["NAME hidden, local model down"] += 1
            return "[NAME]"

        pieces = re.split(r"(\[[A-Z_]+(?:_[A-Z0-9]+)?\])", result.text)
        result.text = "".join(piece if TOKEN_RE.fullmatch(piece) or re.fullmatch(r"\[[A-Z_]+\]", piece) else re.sub(r"(?<![\w@./-])[A-Z][A-Za-z'\-]+(?![\w@])", hide, piece) for piece in pieces)
        return result

    def _mask_once(self, text: str, origin: str, noisy: bool = False) -> Masked:
        if not text:
            return Masked(text or "")
        result = Masked("")
        out, last = [], 0
        for span in self.find(text, noisy):
            token = span.token or self._token_for(span, origin)
            out.append(text[last : span.start])
            out.append(token)
            last = span.end
            result.counts[span.kind] += 1
        out.append(text[last:])
        result.text = "".join(out)
        return result

    def _token_for(self, span: Span, origin: str) -> str:
        if span.kind in ("ID_NUMBER", "ACCOUNT_NO", "VEHICLE_NO", "NUMBER"):
            return f"[{span.kind}]"
        if self.learn:
            token = self.vault.add(span.kind, span.value, origin)
            if token:
                return token
        found = self.vault.token_for(span.kind, span.value)
        return found or f"[{span.kind}]"


def _first_segment(line: str) -> str:
    return re.split(r"\s*(?:\||,|;| - | – |\t|\(|/\s)\s*", line, maxsplit=1)[0].strip()


def _resolve(spans: list[Span], protected: list[tuple[int, int]]) -> list[Span]:
    rank = {"pattern": 0, "known": 1, "rule": 2}
    spans = [s for s in spans if s.end > s.start and not any(a < s.end and s.start < b for a, b in protected)]
    spans.sort(key=lambda s: (s.start, -(s.end - s.start), rank[s.layer]))
    chosen: list[Span] = []
    for span in spans:
        if chosen and span.start < chosen[-1].end:
            last = chosen[-1]
            if span.end > last.end:
                longer = (span.end - span.start) > (last.end - last.start)
                chosen[-1] = replace(span, start=last.start) if longer else replace(last, end=span.end)
            continue
        chosen.append(span)
    return chosen



