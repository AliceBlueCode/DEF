"""Anthropic のアダプタ: system をキャッシュの区切りつきで送る・usage をログに残す・モデルの一覧（2026-12-06）。"""

import logging

import pytest

from def_kari.llm.adapters import anthropic as a


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, ""

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(self.status_code)


_REPLY = {"model": "claude-sonnet-5-5", "stop_reason": "end_turn",
          "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "{\"ok\": true}"}],
          "usage": {"input_tokens": 30, "output_tokens": 12, "output_tokens_details": {"thinking_tokens": 5},
                    "cache_read_input_tokens": 7000, "cache_creation_input_tokens": 0}}


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return _Resp(_REPLY)

    monkeypatch.setattr(a.requests, "post", fake_post)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    return calls


def _chat_fn():
    chat, _ = a.make_chat_fn("https://api.anthropic.com/v1", "anthropic", "claude-sonnet-5-5")
    return chat


def test_the_system_prompt_goes_with_a_cache_breakpoint(sent):
    text = _chat_fn()([{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}], "")
    assert text == "{\"ok\": true}"
    assert sent[0]["system"] == [{"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}}]
    assert sent[0]["messages"] == [{"role": "user", "content": "go"}]


def test_without_a_system_prompt_nothing_is_cached(sent):
    _chat_fn()([{"role": "user", "content": "go"}], "")
    assert "system" not in sent[0]


def test_the_module_chat_caches_the_system_prompt_too(sent):
    a.chat([{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}], "")
    assert sent[0]["system"][0]["cache_control"] == {"type": "ephemeral"}


def test_usage_is_logged_with_thinking_and_cache(sent, caplog):
    with caplog.at_level(logging.INFO, logger="def.llm.anthropic"):
        _chat_fn()([{"role": "user", "content": "go"}], "")
    line = next(r.getMessage() for r in caplog.records if "usage" in r.getMessage())
    assert "in=30" in line and "out=12" in line and "thinking=5" in line
    assert "cache_read=7000" in line and "stop=end_turn" in line


def test_the_model_list_follows_pages_and_keeps_the_api_order(monkeypatch):
    pages = [{"data": [{"id": "m-new"}, {"id": "m-mid"}], "has_more": True, "last_id": "m-mid"},
             {"data": [{"id": "m-old"}], "has_more": False}]
    seen = []

    def fake_get(url, headers=None, params=None, timeout=None):
        seen.append(dict(params))
        return _Resp(pages[len(seen) - 1])

    monkeypatch.setattr(a.requests, "get", fake_get)
    assert a._fetch_models("https://x/v1", "k", "fallback") == ["m-new", "m-mid", "m-old"]
    assert seen[1]["after_id"] == "m-mid"


def test_the_model_list_falls_back_to_the_default(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(a.requests, "get", boom)
    assert a._fetch_models("https://x/v1", "k", "claude-sonnet-5-5") == ["claude-sonnet-5-5"]
