import httpx
import openai

import fha.llm as llm
from fha.knowledge import search


class OpenGuard:
    def check(self, text):
        return None


class Down:
    class responses:
        calls = 0

        @classmethod
        def create(cls, **kwargs):
            cls.calls += 1
            raise openai.APIConnectionError(request=httpx.Request("POST", "http://127.0.0.1:9"))


def test_outage_skips_the_model_for_a_while(monkeypatch):
    monkeypatch.setattr(llm, "_down_until", 0.0)
    monkeypatch.setattr(llm, "log_run", lambda entry, path=None: None)
    model = llm.CloudModel("key", OpenGuard(), None)
    model._client = Down()
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    first = model.ask("t", "gpt-6-luna", "kb-answer-v2", "question", schema)
    second = model.ask("t", "gpt-6-luna", "kb-answer-v2", "question", schema)
    assert first.error == "could not reach the AI service"
    assert "skipped" in second.error and Down.responses.calls == 1


def test_query_vectors_are_cached(monkeypatch):
    monkeypatch.setattr(search, "_VECTORS", {})
    calls = []

    def embedder(texts, tries=3, timeout=None):
        calls.append(texts)
        return [[0.1, 0.2]]

    assert search.query_vector(embedder, "who pays storage") == [0.1, 0.2]
    assert search.query_vector(embedder, "who pays storage") == [0.1, 0.2]
    assert len(calls) == 1
