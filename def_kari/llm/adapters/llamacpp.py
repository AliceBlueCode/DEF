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
- プロファイルの `ban_scripts`（文字の種類の名前の並び）にある文字を含むトークンを、logit_bias で出せなくする。
  Qwen4 は日本語に簡体字やハングルが混じる癖がモデル自体にある（2026-12-14 の確認: 量子化・imatrix・トークナイザは
  原因でなく、Q8_0 でも出る）。癖はモデルのものなので、禁じ方はモデルのプロファイルに置く（2026-12-19 ユーザーの決定）。
  トークンの番号はサーバーの語彙から引いて、サーバーとモデルごとに覚えておく。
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


def _root() -> str:
    """サーバーの根（/tokenize・/detokenize は OpenAI 互換の /v1 の下でなく根にある）。"""
    url = _url()
    return url[:-3] if url.endswith("/v1") else url


def _headers() -> dict:
    api_key = os.environ.get("LLAMACPP_API_KEY")
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def build_body(messages: list[dict], model: str, json_mode: bool, options: dict | None) -> dict:
    """llama-server に送る本体（送らずに確かめられるように分けてある）。"""
    options = dict(options or {})
    body: dict = {"model": model or MODEL or "default", "messages": messages}
    effort = options.get("reasoning_effort")
    thinking = isinstance(effort, str) and effort not in ("", "off")
    # 考えを切る。Qwen4 は enable_thinking=False と reasoning_effort="off" が同じ（モデルの説明）。
    # 知らない値はテンプレートが無視する。llama-server は enable_thinking を既定で true にして渡すので、
    # reasoning_effort だけを送ると Qwen4 のテンプレートが「食い違い」で止める（2026-12-14 の確認）。両方そろえて送る
    no_thinking = {"enable_thinking": False, "reasoning_effort": "off"}
    if json_mode and not thinking:
        body["response_format"] = {"type": "json_object"}
        body["chat_template_kwargs"] = no_thinking
    elif thinking:
        body["chat_template_kwargs"] = {"enable_thinking": True, "reasoning_effort": effort}
    elif effort == "off":
        # プロファイルで切ると決めたら、JSON でない呼び出しでも切る（送らないとサーバーの既定〔考える〕になる）
        body["chat_template_kwargs"] = no_thinking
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


def _is_cjk_ideograph(ch: str) -> bool:
    o = ord(ch)
    return 0x3400 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0x20000 <= o <= 0x3FFFF


def _in_cp932(ch: str) -> bool:
    try:
        ch.encode("cp932")
        return True
    except UnicodeEncodeError:
        return False


# ban_scripts に書ける名前。cp932 を物差しにするのは、JIS X 0213 だと「关」「确」のような簡体字が通るため
# （頰・吞のような正しい字も落ちるが、cp932 に頬などの代わりがある。2026-12-19 の確認）
BAN_SCRIPTS = {
    "kanji_outside_cp932": lambda ch: _is_cjk_ideograph(ch) and not _in_cp932(ch),
    "hangul": lambda ch: 0xAC00 <= ord(ch) <= 0xD7AF or 0x1100 <= ord(ch) <= 0x11FF or 0x3130 <= ord(ch) <= 0x318F,
    "bopomofo": lambda ch: 0x3100 <= ord(ch) <= 0x312F or 0x31A0 <= ord(ch) <= 0x31BF,
}
_VOCAB_BATCH = 4096
_banned_cache: dict[tuple, list[int]] = {}


def _detokenize(session: requests.Session, tokens: list[int]) -> str:
    resp = session.post(f"{_root()}/detokenize", headers=_headers(), json={"tokens": tokens}, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json().get("content") or ""


def _pieces_of(session: requests.Session, ids: list[int], sep: int) -> list[str]:
    """ids の各トークンの文字列。NUL（\\x00）のトークンを区切りに挟んでまとめて引く。区切りを含むトークンが
    あると数が合わないので、その束は半分に割って引き直す。区切りが改行でないのは、改行を含むトークンが語彙の
    あちこちにあって割り直しが数万回になるため（2026-12-19 の確認）。NUL を含むのはほぼ NUL のトークンだけ。"""
    if len(ids) == 1:
        return [_detokenize(session, ids)]
    parts = _detokenize(session, [t for i in ids for t in (i, sep)]).split("\x00")
    if len(parts) == len(ids) + 1 and parts[-1] == "":
        return parts[:-1]
    half = len(ids) // 2
    return _pieces_of(session, ids[:half], sep) + _pieces_of(session, ids[half:], sep)


def _vocab_pieces() -> list[str | None]:
    """サーバーの語彙の全トークンの文字列（番号順）。1トークンで文字にならない（バイトの欠片の）ものは None。"""
    with requests.Session() as session:
        resp = session.get(f"{_url()}/models", headers=_headers(), timeout=5)
        resp.raise_for_status()
        n_vocab = int(resp.json()["data"][0]["meta"]["n_vocab"])
        tok = session.post(f"{_root()}/tokenize", headers=_headers(), json={"content": "\x00"}, timeout=5)
        tok.raise_for_status()
        sep = tok.json()["tokens"]
        if len(sep) != 1:
            raise RuntimeError(f"[LLAMACPP] NUL が1トークンにならない: {sep}")
        pieces: list[str | None] = []
        for start in range(0, n_vocab, _VOCAB_BATCH):
            ids = list(range(start, min(start + _VOCAB_BATCH, n_vocab)))
            pieces.extend(None if "\ufffd" in p else p for p in _pieces_of(session, ids, sep[0]))
    return pieces


def banned_tokens(scripts) -> list[int]:
    """ban_scripts の文字を含むトークンの番号。サーバーと読み込んでいるモデルごとに一度だけ引く。"""
    names = tuple(sorted(set(scripts)))
    unknown = [n for n in names if n not in BAN_SCRIPTS]
    if unknown:   # プロファイルの書き間違いで黙って禁じなくなるのを防ぐ
        raise ValueError(f"[LLAMACPP] ban_scripts に知らない名前: {unknown}（書けるのは {sorted(BAN_SCRIPTS)}）")
    key = (_url(), get_current_model(), names)
    if key not in _banned_cache:
        tests = [BAN_SCRIPTS[n] for n in names]
        pieces = _vocab_pieces()
        _banned_cache[key] = [i for i, p in enumerate(pieces) if p and any(t(c) for c in p for t in tests)]
        _debug_print(f"[LLAMACPP] ban_scripts={list(names)} → {len(_banned_cache[key])} tokens "
                     f"(vocab {len(pieces)}, model={key[1]})")
    return _banned_cache[key]


def chat(messages: list[dict], model: str, json_mode: bool = True, options: dict | None = None) -> str:
    body = build_body(messages, model, json_mode, options)
    scripts = (options or {}).get("ban_scripts")
    if scripts:
        body["logit_bias"] = [[i, False] for i in banned_tokens(scripts)]
    _debug_print(f"[LLAMACPP] request max_tokens={body.get('max_tokens', 'NOT SET')} "
                 f"template_kwargs={body.get('chat_template_kwargs')} banned={len(body.get('logit_bias', []))}")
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
    """読み込んでいるモデル（先頭）と、LLAMACPP_MODELS_DIR の .gguf（DEF から起動するモデルの候補。
    backends.switch_llamacpp_model）。"""
    from def_kari.backends import list_llamacpp_models
    name = get_current_model()
    return ([name] if name else []) + [f for f in list_llamacpp_models() if f != name]
