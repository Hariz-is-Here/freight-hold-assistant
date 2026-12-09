import hashlib
import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import openai
from openai import OpenAI
from psycopg.types.json import Jsonb

from fha import tracing
from fha.privacy.guard import EgressBlocked, Guard
from fha.settings import PROJECT_DIR

PRICES_USD_PER_MILLION = {
    "gpt-6-luna": (Decimal("0.10"), Decimal("0.50")),
    "gpt-5.6-luna": (Decimal("0.20"), Decimal("1.20")),
    "gpt-4.1-mini": (Decimal("0.40"), Decimal("1.60")),
}
PRICES_CHECKED = "7 Dec 2026 on developers.openai.com/api/docs/pricing (input, output per million tokens)"
TIMEOUT_SECONDS = 60
MAX_AT_ONCE = 4
RUN_LOG = PROJECT_DIR / "logs" / "runs.jsonl"
PROMPTS = PROJECT_DIR / "prompts"

_slots = threading.BoundedSemaphore(MAX_AT_ONCE)
SKIP_SECONDS = 60
OUTAGE = (openai.APIConnectionError, openai.InternalServerError, openai.RateLimitError)
_down_until = 0.0
_log_lock = threading.Lock()


@dataclass
class Reply:
    data: dict | None
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    error: str = ""
    cached: bool = False


def prompt(name: str) -> tuple[str, str]:
    path = PROMPTS / f"{name}.md"
    return path.read_text(encoding="utf-8"), name


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> Decimal | None:
    for name, (price_in, price_out) in PRICES_USD_PER_MILLION.items():
        if model == name or model.startswith(name + "-"):
            return ((input_tokens * price_in + output_tokens * price_out) / 1_000_000).quantize(Decimal("0.000001"))
    return None


def _error_text(error: Exception) -> str:
    if isinstance(error, openai.AuthenticationError):
        return "the API key was not accepted"
    if isinstance(error, openai.PermissionDeniedError):
        return "this API key may not use this model"
    if isinstance(error, openai.NotFoundError):
        return "this model is not available to this API key"
    if isinstance(error, openai.RateLimitError):
        return "rate limit or quota reached"
    if isinstance(error, openai.BadRequestError):
        return f"the AI service refused the request: {error.message[:200]}"
    if isinstance(error, openai.APITimeoutError):
        return f"no answer within {TIMEOUT_SECONDS} seconds"
    if isinstance(error, openai.APIConnectionError):
        return "could not reach the AI service"
    if isinstance(error, openai.APIStatusError):
        return f"the AI service returned an error ({error.status_code})"
    return "the AI service failed"


def mark_down(seconds: float = SKIP_SECONDS) -> None:
    global _down_until
    _down_until = time.monotonic() + seconds


def log_run(entry: dict, path: Path = RUN_LOG) -> None:
    entry = {"time": datetime.now().isoformat(timespec="seconds"), **entry}
    path.parent.mkdir(parents=True, exist_ok=True)
    with _log_lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


class CloudModel:
    def __init__(self, api_key: str, guard: Guard, conn=None, effort: str = "low"):
        self.api_key = api_key
        self.guard = guard
        self.conn = conn
        self.effort = effort
        self._client = None

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(api_key=self.api_key, timeout=TIMEOUT_SECONDS, max_retries=3)
        return self._client

    def _cache_key(self, task, model, prompt_version, user_input) -> str:
        return hashlib.sha256(f"{task}\n{model}\n{prompt_version}\n{user_input}".encode("utf-8")).hexdigest()

    def _cached(self, key: str) -> dict | None:
        if self.conn is None:
            return None
        row = self.conn.execute("select output, input_tokens, output_tokens from model_cache where key = %s", (key,)).fetchone()
        return row

    def _remember(self, key, task, model, prompt_version, reply: Reply) -> None:
        if self.conn is None or reply.data is None:
            return
        self.conn.execute(
            "insert into model_cache (key, task, model, prompt_version, output, input_tokens, output_tokens) values (%s, %s, %s, %s, %s, %s, %s) on conflict (key) do nothing",
            (key, task, model, prompt_version, Jsonb(reply.data), reply.input_tokens, reply.output_tokens),
        )

    def ask(self, task: str, model: str, prompt_name: str, user_input: str, schema: dict, use_cache: bool = True) -> Reply:
        version = prompt(prompt_name)[1]
        with tracing.observe(task, as_type="generation", model=model, version=version, input=user_input) as generation:
            reply = self._ask(task, model, prompt_name, user_input, schema, use_cache)
            if generation is not None:
                cost = Decimal(0) if reply.cached else cost_usd(reply.model, reply.input_tokens or 0, reply.output_tokens or 0)
                generation.update(
                    output=reply.data,
                    model=reply.model,
                    usage_details={"input": reply.input_tokens or 0, "output": reply.output_tokens or 0},
                    cost_details={"total": float(cost)} if cost is not None else None,
                    metadata={"cached": reply.cached, "seconds": round(reply.seconds or 0, 2)},
                    level="ERROR" if reply.error else "DEFAULT",
                    status_message=reply.error,
                )
        return reply

    def _ask(self, task: str, model: str, prompt_name: str, user_input: str, schema: dict, use_cache: bool = True) -> Reply:
        instructions, prompt_version = prompt(prompt_name)
        input_hash = hashlib.sha256(user_input.encode("utf-8")).hexdigest()[:16]
        base = {"task": task, "prompt_version": prompt_version, "model_asked": model, "input_sha256": input_hash}
        key = self._cache_key(task, model, prompt_version, user_input)
        if use_cache:
            hit = self._cached(key)
            if hit:
                log_run({**base, "outcome": "cache", "input_tokens": 0, "output_tokens": 0, "cost_usd": "0"})
                return Reply(hit["output"], model, hit["input_tokens"], hit["output_tokens"], cached=True)
        if time.monotonic() < _down_until:
            log_run({**base, "outcome": "skipped", "error": "AI service down a moment ago"})
            return Reply(None, model, error=f"the AI service failed a moment ago, so it is skipped for up to {SKIP_SECONDS} seconds")
        try:
            self.guard.check(instructions + "\n" + user_input)
        except EgressBlocked as blocked:
            log_run({**base, "outcome": "blocked", "findings": dict(blocked.findings)})
            return Reply(None, model, error=str(blocked))
        start = time.perf_counter()
        try:
            options = {"reasoning": {"effort": self.effort}} if not model.startswith("gpt-4") else {}
            with _slots:
                response = self.client.responses.create(
                    model=model,
                    instructions=instructions,
                    input=user_input,
                    text={"format": {"type": "json_schema", "name": task.replace("-", "_"), "strict": True, "schema": schema}},
                    max_output_tokens=8000,
                    store=False,
                    **options,
                )
        except openai.OpenAIError as error:
            if isinstance(error, OUTAGE):
                mark_down()
            reply = Reply(None, model, seconds=time.perf_counter() - start, error=_error_text(error))
            log_run({**base, "outcome": "error", "error": reply.error, "seconds": round(reply.seconds, 2)})
            return reply
        reply = self._reply(response, model, time.perf_counter() - start)
        cost = cost_usd(reply.model, reply.input_tokens, reply.output_tokens)
        log_run(
            {
                **base,
                "model_answered": reply.model,
                "outcome": "ok" if reply.data is not None else "error",
                "error": reply.error,
                "input_tokens": reply.input_tokens,
                "output_tokens": reply.output_tokens,
                "cost_usd": str(cost) if cost is not None else None,
                "seconds": round(reply.seconds, 2),
            }
        )
        self._remember(key, task, model, prompt_version, reply)
        return reply

    def _reply(self, response, model: str, seconds: float) -> Reply:
        usage = response.usage
        tokens = (usage.input_tokens, usage.output_tokens) if usage else (0, 0)
        answered = response.model or model
        if response.status == "incomplete":
            reason = response.incomplete_details.reason if response.incomplete_details else "unknown"
            return Reply(None, answered, *tokens, seconds=seconds, error=f"the answer was cut off ({reason})")
        if any(part.type == "refusal" for item in response.output if item.type == "message" for part in item.content):
            return Reply(None, answered, *tokens, seconds=seconds, error="the model declined to answer")
        try:
            data = json.loads(response.output_text)
        except (TypeError, ValueError):
            return Reply(None, answered, *tokens, seconds=seconds, error="the answer was not valid JSON")
        return Reply(data, answered, *tokens, seconds=seconds)
