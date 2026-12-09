import hashlib
import hmac
import re
from dataclasses import dataclass

from cryptography.fernet import Fernet

KINDS = ("PARTY", "PERSON", "PHONE", "EMAIL", "ADDRESS", "CHAT")
TOKEN_RE = re.compile(r"\[(PARTY|PERSON|PHONE|EMAIL|ADDRESS|CHAT)_([A-Z0-9]+)\]")


def normalise(kind: str, value: str) -> str:
    value = value.strip()
    if kind == "EMAIL":
        return value.lower()
    if kind in ("PHONE", "CHAT"):
        digits = re.sub(r"\D", "", value)
        if kind == "PHONE" and digits.startswith("60") and len(digits) >= 10:
            digits = "0" + digits[2:]
        return digits
    text = value.casefold().replace("sdn. bhd.", "sdn bhd").replace("co.,", "co")
    text = re.sub(r"[.,;:()]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Entry:
    kind: str
    token: str
    value: str
    party_id: str | None
    origin: str


class Vault:
    def __init__(self, key: str):
        if not key:
            raise ValueError("VAULT_KEY is not set. Run python -m fha setup, or put a key made with python -m fha new-key in .env")
        self._fernet = Fernet(key.encode())
        self._lookup_key = hashlib.sha256(b"fha-vault-lookup:" + key.encode()).digest()
        self._entries: list[Entry] | None = None

    def lookup(self, kind: str, value: str) -> bytes:
        return hmac.new(self._lookup_key, f"{kind}:{normalise(kind, value)}".encode(), hashlib.sha256).digest()

    def encrypt(self, value: str) -> bytes:
        return self._fernet.encrypt(value.encode())

    def decrypt(self, blob: bytes) -> str:
        return self._fernet.decrypt(bytes(blob)).decode()

    def make_token(self, kind: str, party_id: str | None, number: int) -> str:
        if kind == "PARTY" and party_id:
            return f"[PARTY_{party_id}]"
        return f"[{kind}_{number:04d}]"

    def add(self, kind: str, value: str, origin: str, party_id: str | None = None, alias_of: str | None = None) -> str | None:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind}")
        if not normalise(kind, value):
            return None
        lookup = self.lookup(kind, value)
        found = self._find(kind, lookup)
        if found:
            return found
        token = self._insert(kind, lookup, self.encrypt(value.strip()), party_id, origin, alias_of)
        self._entries = None
        return token

    def token_for(self, kind: str, value: str) -> str | None:
        return self._find(kind, self.lookup(kind, value))

    def entries(self) -> list[Entry]:
        if self._entries is None:
            self._entries = [
                Entry(row["kind"], row["token"], self.decrypt(row["value_enc"]), row["party_id"], row["origin"])
                for row in self._rows()
            ]
        return self._entries

    def value_of(self, token: str) -> str | None:
        for entry in self.entries():
            if entry.token == token:
                return entry.value
        return None

    def reveal(self, text: str) -> str:
        values = {}
        for entry in self.entries():
            values.setdefault(entry.token, entry.value)
        return TOKEN_RE.sub(lambda m: values.get(m.group(0), m.group(0)), text)

    def _find(self, kind: str, lookup: bytes) -> str | None:
        raise NotImplementedError

    def _insert(self, kind, lookup, value_enc, party_id, origin, alias_of) -> str:
        raise NotImplementedError

    def _rows(self) -> list[dict]:
        raise NotImplementedError


class MemoryVault(Vault):
    def __init__(self, key: str | None = None):
        super().__init__(key or Fernet.generate_key().decode())
        self._store: list[dict] = []

    def _find(self, kind, lookup):
        for row in self._store:
            if row["kind"] == kind and row["lookup"] == lookup:
                return row["token"]
        return None

    def _insert(self, kind, lookup, value_enc, party_id, origin, alias_of):
        if alias_of:
            token = alias_of
        elif kind == "PARTY" and party_id:
            token = self.make_token(kind, party_id, 0)
        else:
            token = self.make_token(kind, None, len({r["token"] for r in self._store if r["kind"] == kind}) + 1)
        self._store.append(
            {"kind": kind, "token": token, "lookup": lookup, "value_enc": value_enc, "party_id": party_id, "origin": origin}
        )
        return token

    def _rows(self):
        return list(self._store)


class PostgresVault(Vault):
    def __init__(self, key: str, conn):
        super().__init__(key)
        self.conn = conn

    def _find(self, kind, lookup):
        row = self.conn.execute("select token from vault where kind = %s and lookup = %s", (kind, lookup)).fetchone()
        return row["token"] if row else None

    def _insert(self, kind, lookup, value_enc, party_id, origin, alias_of):
        with self.conn.transaction():
            self.conn.execute("select pg_advisory_xact_lock(hashtext('vault:' || %s))", (kind,))
            row = self.conn.execute("select token from vault where kind = %s and lookup = %s", (kind, lookup)).fetchone()
            if row:
                return row["token"]
            if alias_of:
                token = alias_of
            elif kind == "PARTY" and party_id:
                token = self.make_token(kind, party_id, 0)
            else:
                count = self.conn.execute("select count(distinct token) as n from vault where kind = %s", (kind,)).fetchone()["n"]
                token = self.make_token(kind, None, count + 1)
            self.conn.execute(
                "insert into vault (kind, token, lookup, value_enc, party_id, origin) values (%s, %s, %s, %s, %s, %s)",
                (kind, token, lookup, value_enc, party_id, origin),
            )
        return token

    def _rows(self):
        return self.conn.execute("select kind, token, value_enc, party_id, origin from vault order by id").fetchall()
