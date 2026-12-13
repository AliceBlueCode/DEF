"""LlamaCppAdapter: llama.cpp の llama-server（ローカル、OpenAI 互換 API）。

TGW を通さず、新しい llama.cpp で直接モデルを動かすための口（2026-12-14 ユーザーの決定: DEF に組み込みの口として
足す。TGW の中の llama.cpp が新しいモデル〔Qwen4〕に追いつくのを待たないため）。llama-server は DEF の外で起動する
（モデルの GGUF・--n-cpu-moe・文脈の長さなどは起動の時に決める）。起動と停止を DEF が持つのは後で考える。

互換の口（compatible.py）との違い:
- モデルのプロファイルの生成の設定（温度・top_p など）を渡す。
- 考える量を決める。JSON を求める呼び出しでは、既定で考えを切る（TGW の口と同じ。考えてから答えるモデルに
  最初のトークンから文法をかけると、考えを書けずに `{}` で終わる。2026-11-29 の TGW での確認）。プロファイルに
  `reasoning_effort`（off 以外）があれば、考えさせて、文法はかけない（JSON は呼び出し側が取り出す）。
- 本文が空で、考えた中身にだけ答えがある時は、そこから拾う。
- 待ち時間は TGW と同じ 600 秒（専門家の層をメモリに逃がした大きいモデルで、長い返事が 120 秒で切れないように）。
"""

import os

import requests

from def_kari.llm.adapters.tgw import _THINKING_PROCESS_RE, _debug_print, _extract_from_reasoning

LLAMACPP_URL = os.environ.get("LLAMACPP_URL", "http://127.0.0.1:8080/v1")
MODEL = ""
TIMEOUT = 600

# プロファイルの generation_params から、そのまま渡す生成の設定（llama-server の OpenAI 互換の口が受け取る名前）
_SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty")


def _url() -> str:
    return os.environ.get("LLAMACPP_URL", LLAMACPP_URL).rstrip("/")


def _headers() -> dict:
    api_key = os.environ.get("LLAMACPP_API_KEY")
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def build_body(messages: list[dict], model: str, json_mode: bool, options: dict | None) -> dict:
    """llama-server に送る本体（送らずに確かめられるように分けてある）。"""
    options = dict(options or {})
    body: dict = {"model": model or MODEL or "default", "messages": messages}
    effort = options.get("reasoning_effort")
    thinking = isinstance(effort, str) and effort not in ("", "off")
    if json_mode and not thinking:
        body["response_format"] = {"type": "json_object"}
        # 考えを切る。Qwen4 は enable_thinking=False と reasoning_effort="off" が同じ（モデルの説明）。
        # 知らない値はテンプレートが無視する
        body["chat_template_kwargs"] = {"enable_thinking": False, "reasoning_effort": "off"}
    elif thinking:
        body["chat_template_kwargs"] = {"reasoning_effort": effort}
    elif "enable_thinking" in options:
        body["chat_template_kwargs"] = {"enable_thinking": bool(options["enable_thinking"])}
    if "num_predict" in options:
        body["max_tokens"] = options["num_predict"]
    for key in _SAMPLING_KEYS:
        if key in options:
            body[key] = options[key]
    if "repetition_penalty" in options:   # TGW の名前。llama-server は repeat_penalty
        body["repeat_penalty"] = options["repetition_penalty"]
    return body


def chat(messages: list[dict], model: str, json_mode: bool = True, options: dict | None = None) -> str:
    body = build_body(messages, model, json_mode, options)
    _debug_print(f"[LLAMACPP] request max_tokens={body.get('max_tokens', 'NOT SET')} "
                 f"template_kwargs={body.get('chat_template_kwargs')}")
    resp = requests.post(f"{_url()}/chat/completions", headers=_headers(), json=body, timeout=TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    msg = data["choices"][0]["message"]
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning_content") or ""
    usage = data.get("usage") or {}
    _debug_print(f"[LLAMACPP] content len={len(content)}, reasoning len={len(reasoning)}, "
                 f"prompt_tokens={usage.get('prompt_tokens')}, completion_tokens={usage.get('completion_tokens')}, "
                 f"finish={data['choices'][0].get('finish_reason')}")
    if not content and reasoning:
        _debug_print(f"[LLAMACPP] reasoning (last 300): ...{reasoning[-300:]}")
        content = _extract_from_reasoning(reasoning)
    if _THINKING_PROCESS_RE.match(content):
        content = _extract_from_reasoning(content)
    return content


def get_current_model() -> str:
    """llama-server が読み込んでいるモデルの名前（ファイル名。起動の --alias があればそれ）。取れなければ空。
    プロファイル（data/llm_model_profiles.json）はこの名前で引く。"""
    try:
        resp = requests.get(f"{_url()}/models", headers=_headers(), timeout=5)
        if resp.ok:
            items = resp.json().get("data") or []
            if items:
                name = str(items[0].get("id") or "")
                return os.path.basename(name.replace("\\", "/"))
    except requests.RequestException:
        pass
    return ""


def list_models() -> list[str]:
    name = get_current_model()
    return [name] if name else []
