"""llama.cpp の llama-server の口（llamacpp.py。2026-12-14）。

互換の口（compatible.py）に無いもの: 生成の設定を渡す・考える量を決める・考えた中身から答えを拾う・
読み込んでいるモデルの名前でプロファイルを引く。手元のバックエンドとして扱う（向け先がこの機械の時だけ）。
"""
from unittest.mock import MagicMock, patch

import pytest

from def_kari.llm.adapters import llamacpp
from def_kari.llm import backend_guard as bg

MSG = [{"role": "user", "content": "hi"}]


def _resp(content="ok", reasoning="", finish="stop"):
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.ok = True
    r.json.return_value = {"choices": [{"message": {"content": content, "reasoning_content": reasoning},
                                        "finish_reason": finish}],
                           "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
    return r


# ── 送るもの ─────────────────────────────────────────────────

def test_json_without_thinking_turns_thinking_off_and_asks_for_json():
    """既定: JSON を求める呼び出しは考えを切って、JSON の文法をかける（TGW の口と同じ理由）。"""
    body = llamacpp.build_body(MSG, "m", True, {})
    assert body["response_format"] == {"type": "json_object"}
    assert body["chat_template_kwargs"] == {"enable_thinking": False, "reasoning_effort": "off"}


@pytest.mark.parametrize("effort", ["low", "high"])
def test_json_with_thinking_does_not_bind_the_first_token(effort):
    """プロファイルで考えさせる時は文法をかけない（考えを書けずに `{}` で終わるため）。"""
    body = llamacpp.build_body(MSG, "m", True, {"reasoning_effort": effort})
    assert "response_format" not in body and body["chat_template_kwargs"] == {"reasoning_effort": effort}


@pytest.mark.parametrize("opts,kwargs", [
    ({}, None),
    ({"enable_thinking": False}, {"enable_thinking": False}),
    ({"reasoning_effort": "off"}, None),
    ({"reasoning_effort": "low"}, {"reasoning_effort": "low"}),
])
def test_plain_text_follows_the_profile(opts, kwargs):
    body = llamacpp.build_body(MSG, "m", False, opts)
    assert "response_format" not in body and body.get("chat_template_kwargs") == kwargs


def test_the_profiles_sampling_is_passed():
    """互換の口は出力の長さしか送らない。比べるには、モデルの推奨の設定が渡る必要がある。"""
    opts = {"num_predict": 900, "temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
            "presence_penalty": 1.5, "frequency_penalty": 0.1, "repetition_penalty": 1.05, "unknown": 1}
    body = llamacpp.build_body(MSG, "", False, opts)
    assert body["max_tokens"] == 900 and body["repeat_penalty"] == 1.05
    assert {k: body[k] for k in ("temperature", "top_p", "top_k", "min_p", "presence_penalty",
                                 "frequency_penalty")} == {"temperature": 0.7, "top_p": 0.8, "top_k": 20,
                                                           "min_p": 0.0, "presence_penalty": 1.5,
                                                           "frequency_penalty": 0.1}
    assert "unknown" not in body and "repetition_penalty" not in body and body["model"] == "default"


def test_chat_posts_to_the_server_with_a_long_timeout(monkeypatch):
    monkeypatch.setenv("LLAMACPP_URL", "http://127.0.0.1:8090/v1/")
    with patch("def_kari.llm.adapters.llamacpp.requests.post", return_value=_resp('{"a": 1}')) as post:
        assert llamacpp.chat(MSG, "m", json_mode=True) == '{"a": 1}'
    assert post.call_args.args[0] == "http://127.0.0.1:8090/v1/chat/completions"
    assert post.call_args.kwargs["timeout"] == 600


def test_an_answer_only_in_the_reasoning_is_picked_up():
    with patch("def_kari.llm.adapters.llamacpp.requests.post",
               return_value=_resp("", reasoning='考える。\n{"narration": "霧。"}')):
        assert llamacpp.chat(MSG, "m", json_mode=False) == '{"narration": "霧。"}'


# ── 読み込んでいるモデル ──────────────────────────────────────

@pytest.mark.parametrize("ident,name", [
    ("E:\\models\\Qwen4-35B-A3B-Q4_K_M.gguf", "Qwen4-35B-A3B-Q4_K_M.gguf"),
    ("/models/x.gguf", "x.gguf"), ("my-alias", "my-alias"),
])
def test_the_loaded_model_is_named_by_its_file(ident, name):
    r = MagicMock(ok=True)
    r.json.return_value = {"data": [{"id": ident}]}
    with patch("def_kari.llm.adapters.llamacpp.requests.get", return_value=r):
        assert llamacpp.get_current_model() == name and llamacpp.list_models() == [name]


def test_no_server_means_no_model():
    import requests
    with patch("def_kari.llm.adapters.llamacpp.requests.get", side_effect=requests.ConnectionError()):
        assert llamacpp.get_current_model() == "" and llamacpp.list_models() == []


def test_the_profile_is_looked_up_by_the_loaded_model(monkeypatch):
    """プラグインの口は、読み込んでいるモデルのプロファイルの生成の設定を土台にする（TGW と同じ）。"""
    from def_kari.api.routes import session_plugin_bridge as bridge
    from def_kari.models import registry
    monkeypatch.setattr(llamacpp, "get_current_model", lambda: "Q.gguf")
    monkeypatch.setattr(registry, "get_llm_profile",
                        lambda n: {"generation_params": {"temperature": 0.7}} if n == "Q.gguf" else {})
    assert bridge._profile_options("llamacpp") == {"temperature": 0.7}
    assert bridge._model_name("llamacpp") == "Q.gguf"
    assert bridge._profile_options("ollama") == {}


# ── 登録と、手元かどうか ─────────────────────────────────────

def test_it_is_registered_as_a_builtin_local_backend():
    from def_kari.llm.backend import LLM_BACKENDS, LLM_BACKEND_LABELS
    from def_kari import compatible_backends_store as store
    # chat はテストの間 conftest が差し替える（本物の LLM を呼ばない）ので、一覧と名前の口で見る
    assert LLM_BACKENDS["llamacpp"]["list_models"] is llamacpp.list_models
    assert "llama.cpp" in LLM_BACKEND_LABELS["llamacpp"]
    assert "llamacpp" in store.reserved_names()


@pytest.mark.parametrize("url,local", [
    ("http://127.0.0.1:8080/v1", True), ("http://localhost:8090/v1", True),
    ("http://192.168.1.20:8080/v1", False), ("https://llama.example.invalid/v1", False),
])
def test_it_is_local_only_when_it_points_to_this_machine(monkeypatch, url, local):
    monkeypatch.setenv("LLAMACPP_URL", url)
    with patch("def_kari.compatible_backends_store.has_backend", return_value=False):
        assert bg.is_local("llm", "llamacpp") is local
