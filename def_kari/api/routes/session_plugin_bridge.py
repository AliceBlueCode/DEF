"""プラグインが卓の中で使う DEF の機能（`PluginApi.llm_chat`・`PluginApi.emit` の中身。基本設計書 11.4）。

- プラグインが使えるのは、自分のルールシステムの卓だけ（ほかの卓の LLM を呼んだり、イベントを出したりしない）。
- LLM への送信は、外部への送信の確かめ（`backend_guard`、呼び出しの役つき。B-021）と `vram_lock`（B-051）を
  必ず通る。プラグインにバックエンドを直接呼ぶ道は渡さない。
- イベントは DEF のイベントの発行を通す。配るときは、見せてよいものの境界（`event_view`）を必ず通る
  （`session_ws._ws_broadcast_handler`）。

GM をサーバー側から呼ぶ卓（`gm_driver`）は、この `llm_chat` で GM 役の LLM を呼ぶ（差し込み口 2）。
"""

import logging
import os

from def_kari.api.routes.session_state import _sessions

_log = logging.getLogger("def.trpg")

_VRAM_LOCK_TIMEOUT_SECONDS = float(os.environ.get("DEF_VRAM_LOCK_TIMEOUT", "60"))


class PluginCallError(RuntimeError):
    """プラグインの呼び出しを DEF が断った（卓が違う・役が無い・外部への送信を許さない・混んでいる・失敗した）。"""


def _own_session(rule_systems: frozenset, session_id: str) -> dict:
    session = _sessions.get(session_id)
    if not session:
        raise PluginCallError(f"session not found: {session_id!r}")
    if session.get("trpg_rule_system") not in rule_systems:
        raise PluginCallError("this session does not belong to the plugin's rule system")
    return session


def _profile_options(backend_id: str) -> dict:
    """読み込んでいるモデルのプロファイルの `generation_params`（TGW と llama.cpp だけ。gm_agent と同じ取り方）。"""
    from def_kari.llm.backend import loaded_model_name
    from def_kari.models.registry import get_llm_profile
    name = loaded_model_name(backend_id)
    return dict(get_llm_profile(name).get("generation_params", {})) if name else {}


def _model_name(backend_id: str) -> str:
    """そのバックエンドで今使うモデルの名前。TGW と llama.cpp は読み込んでいるモデル（設定の名前ではない）、
    ほかは設定かバックエンドの既定。分からなければ空。"""
    if backend_id in ("textgen_webui", "llamacpp"):
        from def_kari.llm.backend import loaded_model_name
        return loaded_model_name(backend_id)
    from def_kari.api.routes.session_image import _resolve_model
    return _resolve_model(backend_id) or ""


def _ai_keeper(session: dict) -> str:
    """卓の AI のキーパーのキャラクターの ID（いなければ空）。人間のキーパーの卓は空。"""
    if session.get("human_keeper"):
        return ""
    return str(session.get("keeper_char_id") or "")


def _backend_of(session: dict, role: str | None) -> str:
    """その役の呼び出しに使うバックエンド。GM の役は、キーパーに割り当てたバックエンド（AI設定）があればそれ、
    無ければ卓のバックエンド（DEF の GM と同じ。session_gameplay の `_effective_backend`。2026-12-13
    ユーザーの決定: プラグインの GM も、キーパーのバックエンドで呼ぶ）。"""
    from def_kari.llm.backend import DEFAULT_LLM_BACKEND
    if role == "gm":
        keeper = _ai_keeper(session)
        own = (session.get("char_backends") or {}).get(keeper) if keeper else None
        if own:
            return own
    return session.get("backend") or DEFAULT_LLM_BACKEND


def llm_info(rule_systems: frozenset, session_id: str, role: str | None = None) -> dict:
    """卓の LLM のバックエンドと、今のモデルの名前（プラグインが、どのモデルで遊んだかを記録に残すため）。
    `role` を渡すと、その役の呼び出しに使うもの（GM はキーパーのバックエンドのことがある）。
    卓が無い・違うなら PluginCallError。モデルが分からなければ `model` は空。"""
    session = _own_session(rule_systems, session_id)
    backend_id = _backend_of(session, role)
    try:
        model = _model_name(backend_id)
    except Exception as e:  # 名前が引けなくても卓は止めない
        _log.warning("[plugin llm] could not resolve the model of %s: %s", backend_id, e)
        model = ""
    return {"backend": backend_id, "model": model}


def llm_chat(rule_systems: frozenset, session_id: str, messages: list, *, role: str,
             json_mode: bool = False, options: dict | None = None) -> str:
    """卓のバックエンドで LLM を1回呼び、返った文字列を返す。断ったとき・失敗したときは PluginCallError。"""
    from def_kari.llm import backend_guard as _backend_guard
    from def_kari.llm.backend import DEFAULT_LLM_BACKEND, LLM_BACKENDS
    session = _own_session(rule_systems, session_id)
    if role not in _backend_guard.ROLES:
        raise PluginCallError(f"unknown role: {role!r} (one of {sorted(_backend_guard.ROLES)})")
    if not isinstance(messages, list) or not all(
            isinstance(m, dict) and isinstance(m.get("role"), str) and isinstance(m.get("content"), str)
            for m in messages):
        raise PluginCallError("messages must be a list of {role, content}")
    backend_id = _backend_of(session, role)
    if backend_id not in LLM_BACKENDS:
        raise PluginCallError(f"unknown LLM backend: {backend_id!r}")
    from def_kari.api.routes.session_image import _resolve_model
    model = _resolve_model(backend_id)
    try:
        _backend_guard.check(session, "llm", backend_id, model, role=role)
    except _backend_guard.ExternalServiceRefused as e:
        raise PluginCallError(str(e)) from e
    # 読み込んでいるモデルのプロファイルの生成の設定（会話の型・温度など）を土台にし、プラグインの値で上書きする。
    # DEF の GM（gm_agent）と同じ。土台が無いと、会話の型の違うモデルが指示の区切りを読み違え、言葉が混ざる・
    # JSON が崩れる（2026-11-22、プラグインの卓の実機確認で、プロファイルの無い呼び出しの出力が崩れた）
    opts = {**_profile_options(backend_id), **dict(options or {})}
    from def_kari.resources.vram_lock import get_vram_lock
    lock = get_vram_lock()
    if not lock.acquire(timeout=_VRAM_LOCK_TIMEOUT_SECONDS):
        raise PluginCallError(f"vram_lock busy for over {_VRAM_LOCK_TIMEOUT_SECONDS:.0f}s")
    try:
        text = LLM_BACKENDS[backend_id]["chat"](messages, model, json_mode=json_mode, options=opts)
    except Exception as e:  # バックエンドの失敗は、プラグインが作り直しと既定の動きで扱う（S-359）
        _log.warning("[plugin llm] %s failed (%s): %s: %s", backend_id, role, type(e).__name__, e)
        raise PluginCallError(f"LLM call failed: {type(e).__name__}: {e}") from e
    finally:
        lock.release()
    try:
        loaded = _model_name(backend_id) if backend_id in ("textgen_webui", "llamacpp") else model
    except Exception:
        loaded = model
    _log.info("[plugin llm] session=%s role=%s backend=%s model=%s chars=%d", session_id[:8], role, backend_id,
              loaded or "?", len(text or ""))
    return text or ""


KEEPER_VOICE_MAX = 1000


def keeper_voice(rule_systems: frozenset, session_id: str) -> dict:
    """AI のキーパーの名前と語り口 {"name", "tone", "characteristics"}。AI のキーパーがいなければ {}。
    語り口が無い・読めなければ、名前だけ（`tone` は空。GM の語りの行に「GM（名前）」と出す。2026-12-13）。

    GM の地の文をキーパーらしくするため（2026-12-13 ユーザーの決定: 地の文だけ、語り口だけ渡す）。渡すのは
    `speech_style` の `tone`（話し方）と `characteristics`（語りの癖）だけ。人物設定（persona）は渡さない（DEF
    のキャラクターの、卓に関係の無い部分をプロンプトに入れない）。`openings`・`catchphrase` も渡さない（決まった
    言い回しは、繰り返しの種になる。試しの小隊53・54）。一人称と相手の呼び方は、地の文に要らない。
    卓が無い・違うなら PluginCallError。"""
    from def_kari.characters import load_profiles, _get_pa
    session = _own_session(rule_systems, session_id)
    keeper = _ai_keeper(session)
    if not keeper:
        return {}
    name = str(session.get("keeper_char_name") or keeper)[:100]
    try:
        raw = load_profiles().get(keeper) or {}
        style = _get_pa(raw).get("speech_style") or ""
    except Exception as e:  # キャラクターが読めなくても卓は止めない（語り口なしで語る）
        _log.warning("[plugin] could not read the keeper %s: %s", keeper, e)
        style = ""
    if isinstance(style, dict):
        tone = style.get("tone") if isinstance(style.get("tone"), str) else ""
        chars = [c for c in style.get("characteristics") or [] if isinstance(c, str)] \
            if isinstance(style.get("characteristics"), list) else []
    else:
        tone, chars = (style if isinstance(style, str) else ""), []
    tone = tone.strip()[:KEEPER_VOICE_MAX]
    chars = [c.strip()[:200] for c in chars if c.strip()][:8]
    return {"name": name, "tone": tone, "characteristics": chars}


def table_info(rule_systems: frozenset, session_id: str) -> dict:
    """自分のルールシステムの卓の、プラグインが知ってよい少しの値（写し）。卓が無い・違うなら PluginCallError。

    - `campaign_id`: 卓を作ったときの続きものの ID（persistence の口。手番の口 `handle_request` には卓の ID
      しか来ないため、どの続きものの卓かをここで引く）。
    - `paused`: ホストが止めた（`/ai_pause`）か、口の失敗で止めた（`ai_paused`）。手番を自分で回す卓は、
      これが True の間は進めない。`plugin_error` は、口の失敗で止めたときだけ True。
    - `human_char_ids`: 人間の参加者が演じている DEF のキャラ（引き継ぎで AI に戻ったものは入らない）。
      `host_char_id`: ホストが演じているキャラ（キーパー専任なら空。session_visibility.host_plays）。
      `online`: オンラインの卓か（第2段階 2a、2026-12-19）。
    - `auto`: 自動進行（▶▶自動）が入っているか。手番を自分で回す卓は、切れている間は「次の発言」（`resume`）の
      たびに1歩だけ進める（2026-12-19）。止める（`paused`）とは別。
    """
    from def_kari.api.routes.session_visibility import host_plays
    session = _own_session(rule_systems, session_id)
    return {
        "session_id": session_id,
        "campaign_id": session.get("campaign_id") or None,
        "rulebook_id": session.get("trpg_rulebook") or "",
        "rule_system": session.get("trpg_rule_system") or "",
        "plugin_version": session.get("trpg_plugin_version") or "",
        "paused": bool(session.get("ai_paused")),
        "plugin_error": bool(session.get("plugin_error")),
        "human_char_ids": [str(c) for c in session.get("human_char_ids") or []],
        "host_char_id": host_plays(session),
        "online": bool(session.get("online_mode")),
        "auto": bool(session.get("auto_advance")),
    }


def emit(rule_systems: frozenset, session_id: str, event_type: str, payload: dict) -> None:
    """卓にイベントを出す。配るときに見せてよいものの境界を通る。"""
    from def_kari.gm.events import game_event_bus
    _own_session(rule_systems, session_id)
    if not isinstance(event_type, str) or not event_type:
        raise PluginCallError("event_type must be a non-empty string")
    if not isinstance(payload, dict):
        raise PluginCallError("payload must be a JSON object")
    game_event_bus.emit(session_id, event_type, payload)
