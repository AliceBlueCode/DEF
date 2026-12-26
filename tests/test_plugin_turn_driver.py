"""手番を自分で回すルールシステムの卓（turn_driver。差し込み口 1、基本設計書 11.4）。

手順6の5。架空のルールシステムのプラグインだけで確かめる（B-008）。
- セッションの状態を変える DEF の操作は、許可リストの外なら 409（ルーターのすべての操作を走査して確かめる。
  後から足された操作も、許可リストに入れない限り断られる）。
- 再開・人間の手番の入力・ホストから GM への指示は、口の handle_request に回る。
- DEF の AI の手番の処理（_run_ai_turns）は動かない。
"""

import re
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from def_kari.api.main import app
from def_kari.api.routes import session_state
from def_kari.api.routes.session_auth import issue_player_jwt
from def_kari.api.routes.session_state import _sessions
from def_kari.trpg import plugins, registry

SAMPLE = Path(__file__).parent / "fixtures" / "plugins" / "sample_grid"

_INIT = '''
class S:
    id = "sample_grid"
    capabilities = frozenset({"turn_driver", "persistence"})
    calls = []
    def validate_rulebook(self, d): return []
    def general_check(self, r, v, rb, **o): return {}
    def allowed_skills(self, rb): return frozenset()
    def dice_notation(self, rb): return "1d20"
    def build_rule_context(self, rb, sc, lang): return ""
    def check_create(self, req): return ""
    def uses_def_autosave(self, s): return False
    def list_campaigns(self, rb): return []
    def allows_vote(self, s, a, k): return False
    seen = []
    refuse_resume = False
    def handle_request(self, session_id, audience, request):
        S.calls.append((session_id, audience, request))
        from def_kari.api.routes.session_state import _sessions as _s
        S.seen.append((_s[session_id].get("ai_paused"), bool(_s[session_id].get("plugin_error"))))
        if request["kind"] == "resume" and S.refuse_resume:
            return {"accepted": False, "reason": "not now"}
        if request["data"].get("text") == "boom":
            raise RuntimeError("broken plugin")
        if request["data"].get("text") == "no":
            return {"accepted": False, "reason": "not your turn"}
        if request["data"].get("text") == "odd":
            return "accepted"
        return {"accepted": True, "reason": "", "revision": 7}
def register(api):
    return S()
'''

SID = "_turn_table"


@pytest.fixture
def table(monkeypatch, tmp_path):
    saved = dict(registry._REGISTRY)
    saved_loaded = registry._BUILTIN_LOADED
    registry._REGISTRY.clear()
    registry._BUILTIN_LOADED = False
    plugins._reset_for_tests()
    dst = tmp_path / "sample_grid"
    shutil.copytree(SAMPLE, dst)
    (dst / "sample_grid_plugin" / "__init__.py").write_text(_INIT, encoding="utf-8")
    monkeypatch.setenv("TRPG_PLUGIN_PATHS", str(dst))
    registry.load_all()
    system = registry.get("sample_grid")
    assert system is not None
    system.calls.clear()
    system.seen.clear()
    type(system).refuse_resume = False
    host = issue_player_jwt(SID, "host")
    player = issue_player_jwt(SID, "player", "char_a")
    _sessions[SID] = {
        "id": SID, "trpg_mode": True, "trpg_rulebook": "gb", "trpg_rule_system": "sample_grid",
        "trpg_plugin_version": "0.1.0", "campaign_id": "c1", "host_token": host, "lobby_active": False,
        "players": {host: "", player: "char_a"}, "token_to_participant": {}, "history": [],
        "initiative": ["char_a"], "turn": 0, "round": 1, "name_map": {"char_a": "A"},
        "human_char_ids": ["char_a"], "ai_paused": True, "plugin_error": {"method": "x"},
    }
    yield {"system": system, "host": host, "player": player}
    _sessions.pop(SID, None)
    registry._REGISTRY.clear()
    registry._REGISTRY.update(saved)
    registry._BUILTIN_LOADED = saved_loaded
    plugins._reset_for_tests()
    for name in [m for m in sys.modules if m.startswith("def_trpg_plugin_")]:
        sys.modules.pop(name, None)


def _session_routes():
    """/api/session/{session_id}... の HTTP の操作（WS を除く）。"""
    out = []
    # app.routes は include した router を遅延で包むので、セッションの router を直接走査する
    for router in (session_state.router, session_state.local_router):
        for r in router.routes:
            if isinstance(r, APIRoute) and r.path.startswith("/{session_id}"):
                for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                    out.append((m, "/api/session" + r.path, r.endpoint.__name__))
    assert len(out) > 30
    return out


def _fill(path):
    return re.sub(r"\{(\w+)\}", lambda m: SID if m.group(1) == "session_id" else "x1", path)


ALLOWED = session_state._TURN_DRIVER_PASS | session_state._TURN_DRIVER_HANDLE


def test_allowlist_names_are_real_endpoints():
    names = {name for _m, _p, name in _session_routes()}
    assert ALLOWED <= names, ALLOWED - names


@pytest.mark.parametrize("method,path,name", [r for r in _session_routes() if r[2] not in ALLOWED],
                         ids=lambda v: v if isinstance(v, str) and v.startswith("/") else None)
def test_every_other_operation_is_refused(table, method, path, name):
    with TestClient(app) as client:
        r = client.request(method, _fill(path), json={}, headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 409, (name, r.status_code, r.text[:200])
    assert "runs its own turns" in r.text


def test_other_tables_are_not_gated(table):
    _sessions[SID]["trpg_rule_system"] = "def_original"
    _sessions[SID]["trpg_plugin_version"] = ""
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/designate", json={},
                        headers={"Authorization": f"Bearer {table['host']}"})
    assert "runs its own turns" not in r.text


def test_resume_goes_to_the_rule_system_and_clears_the_pause(table):
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/ai_resume", headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 200 and r.json()["revision"] == 7
    sid, audience, request = table["system"].calls[-1]
    assert (sid, audience, request["kind"]) == (SID, {"role": "host", "char_id": ""}, "resume")
    assert _sessions[SID]["ai_paused"] is False and "plugin_error" not in _sessions[SID]
    assert _sessions[SID].get("ai_task") is None  # DEF の AI の手番の処理は動かない


def test_resume_clears_the_pause_before_the_rule_system_hears_it(table):
    """手番を自分で回すプラグインは、再開を受けたら裏の列を起こす。列が先に卓を見ても止まっていないこと。"""
    with TestClient(app) as client:
        client.post(f"/api/session/{SID}/ai_resume", headers={"Authorization": f"Bearer {table['host']}"})
    assert table["system"].seen[-1] == (False, False)


def test_a_refused_resume_keeps_the_pause(table):
    type(table["system"]).refuse_resume = True
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/ai_resume", headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 409 and "not now" in r.text
    assert _sessions[SID]["ai_paused"] is True and _sessions[SID]["plugin_error"] == {"method": "x"}


def test_a_refused_resume_leaves_auto_off(table):
    """自動を入れる時の再開を口が断ったら、自動の印も戻す（卓の情報の `auto` が口に嘘をつかない）。"""
    type(table["system"]).refuse_resume = True
    with TestClient(app) as client:
        r = client.patch(f"/api/session/{SID}/auto_advance", json={"enabled": True},
                         headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 409 and "not now" in r.text
    assert not _sessions[SID].get("auto_advance")


def test_human_turn_and_keeper_go_to_the_rule_system(table):
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/human_turn", json={"action": "send", "text": "move"},
                        headers={"Authorization": f"Bearer {table['player']}"})
        assert r.status_code == 200, r.text
        r = client.post(f"/api/session/{SID}/keeper", json={"text": "be harsh"},
                        headers={"Authorization": f"Bearer {table['host']}"})
        assert r.status_code == 200, r.text
    kinds = [(c[1]["role"], c[1]["char_id"], c[2]["kind"]) for c in table["system"].calls]
    assert kinds == [("player", "char_a", "human_turn"), ("host", "", "keeper")]
    assert _sessions[SID]["history"] == []  # ホストの指示を共有の履歴に入れない


@pytest.mark.parametrize("text,paused", [("no", False), ("boom", True), ("odd", True)])
def test_refusals_and_failures_are_409(table, text, paused):
    _sessions[SID]["ai_paused"] = False
    _sessions[SID].pop("plugin_error", None)
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/keeper", json={"text": text},
                        headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 409
    assert _sessions[SID]["ai_paused"] is paused


def test_def_ai_turns_never_start_on_these_tables(table):
    from def_kari.api.routes.session_turn_engine import _ensure_ai_turns_running
    _ensure_ai_turns_running(SID, _sessions[SID], unpause=True, restart=True)
    assert _sessions[SID].get("ai_task") is None
    assert _sessions[SID]["ai_paused"] is True  # 停止の解除もしない（口が決める）


# ── 第2段階 2a: 操作欄を口に回す・ホストが PC を演じる卓（2026-12-19） ──

@pytest.mark.parametrize("method,path,body,kind,data", [
    ("post", "retake", None, "undo", {}),
    ("post", "skip", None, "skip", {}),
    ("post", "scene/advance", None, "advance", {}),
    ("post", "dice", {"character_id": "char_a"}, "roll", {"character_id": "char_a"}),
])
def test_the_action_bar_goes_to_the_rule_system(table, method, path, body, kind, data):
    with TestClient(app) as client:
        r = client.request(method.upper(), f"/api/session/{SID}/{path}", json=body or {},
                           headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 200, r.text
    _sid, _audience, request = table["system"].calls[-1]
    assert (request["kind"], request["data"]) == (kind, data)
    assert _sessions[SID]["history"] == []                    # DEF の進行は動かない


def test_auto_on_resumes_through_the_rule_system_and_off_only_turns_auto_off(table):
    """切っても停止（ai_paused）にはしない: 切った後は「次の発言」で1歩づつ進める。自動は卓の情報の `auto` で
    口に渡る（2026-12-19 ユーザー指摘: 「次の発言」も再開で、押すと最後まで回った）。"""
    from def_kari.api.routes.session_plugin_bridge import table_info
    from def_kari.gm.events import game_event_bus
    with TestClient(app) as client:
        h = {"Authorization": f"Bearer {table['host']}"}
        r = client.patch(f"/api/session/{SID}/auto_advance", json={"enabled": True}, headers=h)
        assert r.status_code == 200, r.text
        assert table["system"].calls[-1][2]["kind"] == "resume" and _sessions[SID]["ai_paused"] is False
        assert table_info(frozenset({"sample_grid"}), SID)["auto"] is True
        n = len(table["system"].calls)
        r = client.patch(f"/api/session/{SID}/auto_advance", json={"enabled": False}, headers=h)
        assert r.status_code == 200 and _sessions[SID]["ai_paused"] is False
        assert table_info(frozenset({"sample_grid"}), SID)["auto"] is False
        assert len(table["system"].calls) == n                    # 切るのは自動の印だけ（口には頼まない）
    shown = [e["payload"]["enabled"] for e in game_event_bus.get_log(SID) if e["type"] == "AUTO_ADVANCE_CHANGED"]
    assert shown[-2:] == [True, False]
    assert _sessions[SID].get("ai_task") is None


def test_a_host_who_plays_is_seated_as_the_player_but_keeps_the_host_mark(table):
    _sessions[SID]["host_char_id"] = "char_a"
    with TestClient(app) as client:
        r = client.post(f"/api/session/{SID}/keeper", json={"text": "go"},
                        headers={"Authorization": f"Bearer {table['host']}"})
    assert r.status_code == 200, r.text
    assert table["system"].calls[-1][1] == {"role": "player", "char_id": "char_a", "host": True}


def test_host_plays_only_a_human_character_and_not_as_the_keeper():
    from def_kari.api.routes.session_visibility import host_plays, seated
    host = {"role": "host", "char_id": ""}
    s = {"host_char_id": "a", "human_char_ids": ["a"]}
    assert host_plays(s) == "a" and seated(s, host) == {"role": "player", "char_id": "a", "host": True}
    assert host_plays({**s, "host_keeper_mode": True}) == ""             # キーパー専任
    assert host_plays({**s, "human_char_ids": []}) == ""                 # AI に引き継いだ
    assert host_plays({"human_char_ids": ["a"]}) == ""
    assert seated({**s, "host_keeper_mode": True}, host) == host
    player = {"role": "player", "char_id": "b"}
    assert seated(s, player) == player                                    # ほかの相手はそのまま


def test_table_info_gives_the_seats(table):
    from def_kari.api.routes.session_plugin_bridge import table_info
    _sessions[SID]["host_char_id"] = "char_a"
    info = table_info(frozenset({"sample_grid"}), SID)
    assert (info["human_char_ids"], info["host_char_id"], info["online"]) == (["char_a"], "char_a", False)
    _sessions[SID]["host_keeper_mode"] = True
    assert table_info(frozenset({"sample_grid"}), SID)["host_char_id"] == ""


def test_connecting_asks_the_rule_system_whose_turn_it_is_instead_of_def(table):
    """DEF の進行の状態（initiative の今の番が人間）から WAITING_FOR_HUMAN を送らない。口に聞き直す。"""
    with TestClient(app) as client:
        with client.websocket_connect(f"/api/session/{SID}/ws") as ws:
            ws.send_json({"type": "auth", "token": table["player"]})
            first = ws.receive_json()
            assert first.get("type") != "WAITING_FOR_HUMAN"
    kinds = [c[2]["kind"] for c in table["system"].calls]
    assert "refresh" in kinds
