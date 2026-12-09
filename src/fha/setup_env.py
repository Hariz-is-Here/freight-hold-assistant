import re
import secrets
from pathlib import Path

from cryptography.fernet import Fernet

GENERATED = ("VAULT_KEY", "SESSION_SECRET", "POSTGRES_PASSWORD")


def new_key() -> str:
    return Fernet.generate_key().decode()


def create_env(example: Path, target: Path) -> str:
    if target.exists():
        return f"{target.name} already exists, left as it is"
    password = secrets.token_urlsafe(24)
    values = {
        "VAULT_KEY": new_key(),
        "SESSION_SECRET": secrets.token_urlsafe(48),
        "POSTGRES_PASSWORD": password,
    }
    lines = []
    for line in example.read_text(encoding="utf-8").splitlines():
        name = line.split("=", 1)[0].strip()
        if name in values:
            line = f"{name}={values[name]}"
        elif name == "DATABASE_URL":
            line = re.sub(r"//([^:]+):[^@]*@", lambda m: f"//{m.group(1)}:{password}@", line)
        lines.append(line)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"made {target.name} with a new vault key, session secret and database password. Put your own LLM_API_KEY and TELEGRAM_BOT_TOKEN in it"
