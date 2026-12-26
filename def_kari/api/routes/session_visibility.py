"""見せてよいものの境界（visibility の口。差し込み口 5・6、要求仕様 S-801・S-803、基本設計書 11.4）。

`visibility` を持つルールシステムの卓では、外へ出る道は、相手ごとにこの口が一から作ったものだけを通す。
DEF の今の絞り方（`_PUBLIC_SESSION_KEYS`、`gm_only`）で後から削るのではない。口を持たない卓
（def_original など）は、今までどおりの処理のまま。

今この境界を通す道:
- WS のイベントの配信（`session_ws._ws_broadcast_handler`）と、接続のときの初期の配信（`ws_endpoint`）
- 状態の取得（`GET /api/session/{id}`、`session_gameplay.get_session`）
- イベントのログ（`GET /api/session/{id}/events`）
- 物語の履歴（`GET /api/session/{id}/rule_history`、`history_view`）
LLM の束・画像のプロンプトは prompt_context / image_prompt の口で、GM の呼び出しと一緒に足す。

相手（Audience）は JWT の中身から作る: `{"role": "host" | "gm" | "player" | "observer", "char_id": str}`。
ホストが PC を演じている卓では、口に渡す前に `seated` で `{"role": "player", "char_id": ホストのキャラ, "host": True}`
にする（見え方はそのプレイヤーと同じ。進める権限は JWT のまま。第2段階 2a、2026-12-19）。
口が失敗したら、閉じる側（配らない・返さない）に倒し、卓の進行を止める（B-027）。
"""

import copy

from def_kari.trpg import plugin_hooks

ROLES = ("host", "gm", "player", "observer")
SESSION_VIEW_EVENT = "SESSION_VIEW"


def audience_of(auth_payload: dict | None) -> dict:
    """JWT の中身から相手を作る。知らない役は、いちばん見せない observer にする。"""
    payload = auth_payload if isinstance(auth_payload, dict) else {}
    role = payload.get("role")
    if role not in ROLES:
        role = "observer"
    char_id = payload.get("char_id") if role == "player" else ""
    return {"role": role, "char_id": str(char_id or "")}


def host_plays(session: dict) -> str:
    """ホストが演じている人間のキャラ。演じていなければ空。

    `host_char_id` はオンラインのロビー（lobby_config）か、手元の卓で人間のキャラが1人だけの時（start_session）に
    入る。キーパー専任（`host_keeper_mode`）や、そのキャラを AI に引き継いだ後（human_char_ids から外れる）は空。
    """
    cid = session.get("host_char_id") or ""
    if cid and not session.get("host_keeper_mode") and cid in (session.get("human_char_ids") or []):
        return cid
    return ""


def seated(session: dict, audience: dict) -> dict:
    """口に渡す相手。ホストが PC を演じている卓では、ホストをそのプレイヤーとして渡す（`host: True` を付ける）。

    2026-12-19 の確認: ロビーのホストの役割（キーパー専任・プレイヤー・観戦）は操作欄だけを切り替え、JWT の役は
    host のままなので、口はいつもホストに GM の情報を返していた。"""
    if (audience or {}).get("role") == "host":
        cid = host_plays(session)
        if cid:
            return {"role": "player", "char_id": cid, "host": True}
    return dict(audience or {})


def uses_visibility(session: dict) -> bool:
    return plugin_hooks.has_capability(session, "visibility")


def _on_failure(session: dict, info: dict) -> None:
    from def_kari.api.routes.session_turn_engine import _pause_for_plugin_error
    _pause_for_plugin_error(session, info)


_CLOSED_SESSION_VIEW = {"plugin_error": True}


def _refuse(session: dict, method: str, why: str) -> None:
    """口が約束を破った（形が違う・トークンを混ぜた）。閉じる側に倒し、卓を止める（B-027）。"""
    import logging
    logging.getLogger("def.trpg").error("[visibility] %s of the table's rule system refused: %s", method, why)
    _on_failure(session, {"capability": "visibility", "method": method, "error": why})


def _has_session_token(session: dict, view: dict) -> bool:
    """口が作ったものに、この卓の認証トークンが混ざっていないか（守り1。WS・GET・/events の共通）。"""
    from def_kari.api.routes.session_ws import _contains_token, _session_tokens
    return _contains_token(view, _session_tokens(session))


def session_view(session: dict, audience: dict) -> dict:
    """この相手に返す状態。口が失敗した・dict でない・トークンを混ぜたときは、最小の知らせだけ。"""
    out = plugin_hooks.call(session, "visibility", "session_view", session, seated(session, audience),
                            on_failure=_on_failure)
    if out == _CLOSED_SESSION_VIEW:
        return dict(_CLOSED_SESSION_VIEW)
    if not isinstance(out, dict):
        _refuse(session, "session_view", f"returned {type(out).__name__}, not a JSON object")
        return dict(_CLOSED_SESSION_VIEW)
    if _has_session_token(session, out):
        _refuse(session, "session_view", "the view contained a session token")
        return dict(_CLOSED_SESSION_VIEW)
    return out


def event_view(session: dict, event: dict, audience: dict) -> dict | None:
    """この相手に配るイベント。配らないなら None。形の正しくない返り値・トークンを混ぜたものも配らない。"""
    # 相手ごとに写しを渡す（口が書き換えても、ほかの相手と、ログに残る元のイベントに混ざらない）
    out = plugin_hooks.call(session, "visibility", "event_view", session, copy.deepcopy(event),
                            seated(session, audience), on_failure=_on_failure)
    if out is None:
        return None
    if not isinstance(out, dict) or not isinstance(out.get("type"), str):
        _refuse(session, "event_view", "returned something that is not an event ({type: str, ...})")
        return None
    if _has_session_token(session, out):
        _refuse(session, "event_view", "the event contained a session token")
        return None
    return out


# ── 物語の履歴（history_view。差し込み口 6、基本設計書 11.4） ─────────────
# 口が作った、この相手に見せてよい物語の行。画面は DEF の舞台（吹き出し）に描く。DEF が知るのは描き方の種類
# だけで、ルールシステムの用語は持たない:
#   scene     場面の見出し（「── 見出し ──」）
#   narration GM・NPC の語り（GM の吹き出し。speaker があれば名前に出す）
#   speech    キャラクターの台詞（speaker の吹き出し。action は台詞の前の動き）
#   note      判定・戦闘などの記録（細い行）
HISTORY_KINDS = ("scene", "narration", "speech", "note")
HISTORY_MAX = 500
HISTORY_TEXT_MAX = 4000
HISTORY_SPEAKER_MAX = 60


def _history_entry(raw) -> dict | None:
    """1行の形を確かめる。正しくなければ None（その行だけ描かない）。"""
    if not isinstance(raw, dict):
        return None
    seq, kind, text = raw.get("seq"), raw.get("kind"), raw.get("text")
    if not isinstance(seq, int) or isinstance(seq, bool) or kind not in HISTORY_KINDS or not isinstance(text, str):
        return None
    speaker = raw.get("speaker") or ""
    action = raw.get("action") or ""
    if not isinstance(speaker, str) or not isinstance(action, str):
        return None
    if kind == "speech" and not speaker.strip():
        return None
    entry = {"seq": seq, "kind": kind, "text": text[:HISTORY_TEXT_MAX]}
    if speaker and kind in ("narration", "speech"):
        entry["speaker"] = speaker[:HISTORY_SPEAKER_MAX]
    if action and kind == "speech":
        entry["action"] = action[:HISTORY_TEXT_MAX]
    return entry


def history_view(session: dict, audience: dict) -> tuple[list[dict], int]:
    """(この相手に見せる物語の行, 形が正しくなくて除いた行の数)。

    口が失敗した・リストでない・トークンを混ぜたときは、1行も返さない（閉じる側。卓を止める）。
    長すぎるときは、新しい方から HISTORY_MAX 行だけ。
    """
    out = plugin_hooks.call(session, "visibility", "history_view", session, seated(session, audience),
                            on_failure=_on_failure)
    if out is plugin_hooks.NOT_HANDLED:
        return [], 0          # 口の無い卓（呼ぶ側が uses_visibility で分けるので、ふつうは来ない）
    if not isinstance(out, list):
        _refuse(session, "history_view", f"returned {type(out).__name__}, not a list")
        return [], 0
    entries = [_history_entry(r) for r in out[-HISTORY_MAX:]]
    kept = [e for e in entries if e is not None]
    if _has_session_token(session, kept):
        _refuse(session, "history_view", "the history contained a session token")
        return [], 0
    return kept, len(entries) - len(kept)
