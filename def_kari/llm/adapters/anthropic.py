"""AnthropicAdapter: Anthropic Claude API（外部API）"""

import logging
import os

import requests

ANTHROPIC_API_URL = "https://api.anthropic.com/v1"
MODEL = "claude-sonnet-5-5"
API_VERSION = "2023-06-01"

_log = logging.getLogger("def.llm.anthropic")


def _system_blocks(system_text: str) -> list[dict]:
    """system をキャッシュの区切りつきで渡す（プロンプトキャッシュ。5分）。

    2026-12-06 試しの小隊53: 費用の88%が入力で、1回5千〜7千トークンを毎回まるごと送っていた。GM の system
    （ルールの手引き＋書式）は毎回同じ、PC の system は PC ごとに同じなので、system の終わりで区切れば、2回目から
    その部分はキャッシュから読む（Sonnet 5.5 で入力の1/20）。書き込みは1.25倍なので、system が毎回変わる
    使い方では割高になる。cache_read / cache_write は usage の行で確かめる。"""
    return [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]


def _log_usage(data: dict) -> None:
    """応答の usage をログに出す（課金の確かめ用。コンソールの集計は遅れて出るため）。

    画面のコンソールだけでなく def.log にも残す（2026-12-05、試しの小隊52: print だけでは後から集計できなかった）。
    out は考えた分（thinking）を含む。thinking はその内訳。"""
    u = data.get("usage") or {}
    thinking = (u.get("output_tokens_details") or {}).get("thinking_tokens")
    line = (f"[ANTHROPIC] usage model={data.get('model')}, in={u.get('input_tokens')}, out={u.get('output_tokens')}, "
            f"thinking={thinking}, cache_read={u.get('cache_read_input_tokens')}, "
            f"cache_write={u.get('cache_creation_input_tokens')}, stop={data.get('stop_reason')}")
    _log.info(line)  # コンソールにも出る（ルートのロガーにコンソールとファイルの両方が付いている。api/main.py）


def _fetch_models(api_url: str, key: str, fallback: str) -> list[str]:
    """GET /v1/models でモデル一覧を取る。APIの並び（新しい順）を保つ。

    取れなかったときは既定のモデルだけを返す（選択欄を空にしない）。
    """
    models: list[str] = []
    try:
        params = {"limit": 1000}
        while True:
            resp = requests.get(
                f"{api_url}/models",
                headers={"x-api-key": key, "anthropic-version": API_VERSION},
                params=params,
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            models.extend(m["id"] for m in data.get("data", []) if m.get("id"))
            if not data.get("has_more") or not data.get("last_id"):
                break
            params = {"limit": 1000, "after_id": data["last_id"]}
    except Exception as e:
        print(f"[ANTHROPIC] list models failed: {e}")
    return models or [fallback]


def make_chat_fn(api_url: str, api_key_service: str, default_model: str):
    """JSON定義からAnthropic互換のchat関数を生成する。"""
    def _get_key():
        key = os.environ.get(f"{api_key_service.upper()}_API_KEY")
        if not key:
            try:
                from def_kari.secrets_store import get_api_key
                key = get_api_key(api_key_service)
            except Exception:
                pass
        if not key:
            raise RuntimeError(f"{api_key_service} APIキーが設定されていません。")
        return key

    def _chat(messages, model, json_mode=True, options=None):
        system_text = ""
        api_messages = []
        for m in messages:
            if m["role"] == "system":
                system_text = (system_text + "\n" + m["content"]).strip() if system_text else m["content"]
            else:
                role = "assistant" if m["role"] == "assistant" else "user"
                content = m.get("content") or ""
                if not content:
                    continue
                if api_messages and api_messages[-1]["role"] == role:
                    api_messages[-1]["content"] += "\n" + content
                else:
                    api_messages.append({"role": role, "content": content})

        if not api_messages:
            api_messages.append({"role": "user", "content": system_text or "Hello"})
            system_text = ""

        if api_messages[0]["role"] != "user":
            api_messages.insert(0, {"role": "user", "content": "（会話を続けてください）"})

        body = {
            "model": model or default_model,
            "messages": api_messages,
            "max_tokens": (options or {}).get("num_predict", 1024),
        }
        if system_text:
            body["system"] = _system_blocks(system_text)

        print(f"[ANTHROPIC] request model={body['model']}, max_tokens={body['max_tokens']}, messages={len(api_messages)}")
        resp = requests.post(
            f"{api_url}/messages",
            headers={
                "x-api-key": _get_key(),
                "anthropic-version": API_VERSION,
                "content-type": "application/json",
            },
            json=body,
            timeout=120,
        )
        if resp.status_code != 200:
            print(f"[ANTHROPIC] error {resp.status_code}: {resp.text[:500]}")
        resp.raise_for_status()
        data = resp.json()
        _log_usage(data)
        content_blocks = data.get("content", [])
        return "".join(b.get("text", "") for b in content_blocks if b.get("type") == "text")

    def _list_models():
        try:
            key = _get_key()
        except RuntimeError:
            return [default_model]
        return _fetch_models(api_url, key, default_model)

    return _chat, _list_models


def _api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        try:
            from def_kari.secrets_store import get_api_key
            key = get_api_key("anthropic")
        except Exception:
            pass
    if not key:
        raise RuntimeError(
            "Anthropic APIキーが設定されていません。"
            "APIキー管理から設定してください。"
        )
    return key


def chat(
    messages: list[dict],
    model: str,
    json_mode: bool = True,
    options: dict | None = None,
) -> str:
    system_text = ""
    api_messages = []
    for m in messages:
        if m["role"] == "system":
            system_text = (system_text + "\n" + m["content"]).strip() if system_text else m["content"]
        else:
            role = "assistant" if m["role"] == "assistant" else "user"
            content = m.get("content") or ""
            if not content:
                continue
            # 連続同一ロール回避: 直前と同じロールなら結合
            if api_messages and api_messages[-1]["role"] == role:
                api_messages[-1]["content"] += "\n" + content
            else:
                api_messages.append({"role": role, "content": content})

    if not api_messages:
        api_messages.append({"role": "user", "content": system_text or "Hello"})
        system_text = ""

    # Anthropic APIはuserで始まる必要がある
    if api_messages[0]["role"] != "user":
        api_messages.insert(0, {"role": "user", "content": "（会話を続けてください）"})

    body = {
        "model": model or MODEL,
        "messages": api_messages,
        "max_tokens": (options or {}).get("num_predict", 1024),
    }
    if system_text:
        body["system"] = _system_blocks(system_text)

    print(f"[ANTHROPIC] request model={body['model']}, max_tokens={body['max_tokens']}, messages={len(api_messages)}")
    print(f"[ANTHROPIC] first msg role={api_messages[0]['role']}, content[:100]={api_messages[0]['content'][:100]}")

    resp = requests.post(
        f"{ANTHROPIC_API_URL}/messages",
        headers={
            "x-api-key": _api_key(),
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        },
        json=body,
        timeout=120,
    )
    if resp.status_code != 200:
        print(f"[ANTHROPIC] error {resp.status_code}: {resp.text[:500]}")
    resp.raise_for_status()
    data = resp.json()
    _log_usage(data)
    content_blocks = data.get("content", [])
    return "".join(b.get("text", "") for b in content_blocks if b.get("type") == "text")


def list_models() -> list[str]:
    try:
        key = _api_key()
    except RuntimeError:
        return [MODEL]
    return _fetch_models(ANTHROPIC_API_URL, key, MODEL)
