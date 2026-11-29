"""TGWアダプター(tgw.py)の思考モードの切り替え。

JSONの文法(grammar_string)は最初のトークンから縛るため、考えてから答えるモデル(Qwen3系)は<think>を書けず、
1トークンの`{}`で終わる(2026-11-29、TGWに直接投げて確認)。JSONを求める呼び出しでは`enable_thinking: false`を送る。
"""
from unittest.mock import MagicMock, patch

from def_kari.llm.adapters import tgw


def _mock_response(content='{"a": 1}'):
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"choices": [{"message": {"content": content}}]}
    return resp


def _body(**kwargs):
    with patch("def_kari.llm.adapters.tgw.requests.post", return_value=_mock_response()) as mock_post:
        tgw.chat([{"role": "user", "content": "q"}], "m", **kwargs)
    return mock_post.call_args.kwargs["json"]


def test_json_mode_turns_thinking_off():
    body = _body(json_mode=True)
    assert body["grammar_string"] and body["enable_thinking"] is False


def test_json_mode_keeps_thinking_off_even_if_the_profile_asks_for_it():
    body = _body(json_mode=True, options={"enable_thinking": True})
    assert body["enable_thinking"] is False


def test_without_json_mode_the_profile_decides():
    assert "enable_thinking" not in _body(json_mode=False)
    assert _body(json_mode=False, options={"enable_thinking": False})["enable_thinking"] is False
    assert _body(json_mode=False, options={"enable_thinking": True})["enable_thinking"] is True
