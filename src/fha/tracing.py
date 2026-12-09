import atexit
import os
from contextlib import nullcontext

_state = {"client": None, "ready": False}


def enabled() -> bool:
    keys = os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")
    return bool(keys) and os.environ.get("TRACING", "on").strip().lower() != "off"


def client():
    if not _state["ready"]:
        _state["ready"] = True
        if enabled():
            from langfuse import Langfuse

            _state["client"] = Langfuse(base_url=os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST"))
            atexit.register(_state["client"].flush)
    return _state["client"]


def observe(name: str, as_type: str = "span", **fields):
    langfuse = client()
    return langfuse.start_as_current_observation(name=name, as_type=as_type, **fields) if langfuse else nullcontext()


def graph_config() -> dict:
    if client() is None:
        return {}
    from langfuse.langchain import CallbackHandler

    return {"callbacks": [CallbackHandler()]}
