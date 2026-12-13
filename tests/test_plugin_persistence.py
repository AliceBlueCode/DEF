"""保存と再開をルールシステムが受け持つ卓（persistence の口。差し込み口 F9・10、要求仕様 S-309〜S-312）。

手順6の3。架空のルールシステムのプラグインだけで確かめる（B-008）。
"""

import json
import shutil
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from def_kari.api.main import app
from def_kari.api.routes import session_persistence as sp
from def_kari.api.routes.session_state import _sessions
from def_kari.trpg import plugins, registry, resources

SAMPLE = Path(__file__).parent / "fixtures" / "plugins" / "sample_grid"


@pytest.fixture
def fresh_registry(monkeypatch):
    """レジストリとプラグインの状態を空にし、テストの後で元に戻す（test_trpg_plugins.py と同じ）。"""
    saved = dict(registry._REGISTRY)
    saved_loaded = registry._BUILTIN_LOADED
    registry._REGISTRY.clear()
    registry._BUILTIN_LOADED = False
    plugins._reset_for_tests()
    monkeypatch.delenv("TRPG_PLUGIN_PATHS", raising=False)
    yield
    registry._REGISTRY.clear()
    registry._REGISTRY.update(saved)
    registry._BUILTIN_LOADED = saved_loaded
    plugins._reset_for_tests()
    for name in [m for m in sys.modules if m.startswith("def_trpg_plugin_")]:
        sys.modules.pop(name, None)


def _copy_plugin(tmp_path, init) -> Path:
    dst = tmp_path / "sample_grid"
    shutil.copytree(SAMPLE, dst)
    (dst / "sample_grid_plugin" / "__init__.py").write_text(init, encoding="utf-8")
    return dst


def _use(monkeypatch, path):
    monkeypatch.setenv("TRPG_PLUGIN_PATHS", str(path))
    registry.load_all()

_PERSISTENCE_INIT = '''
class S:
    id = "sample_grid"
    capabilities = frozenset({"persistence"})
    def validate_rulebook(self, d): return []
    def general_check(self, r, v, rb, **o): return {}
    def allowed_skills(self, rb): return frozenset()
    def dice_notation(self, rb): return "1d20"
    def build_rule_context(self, rb, sc, lang): return ""
    # 続きものが有る（c1・c2）ときだけ卓を作る
    def check_create(self, req):
        if req.get("campaign_id") in ("c1", "c2"):
            return ""
        if req.get("campaign_id") == "boom":
            raise RuntimeError("broken plugin")
        if req.get("campaign_id") == "falsy":
            return False
        if req.get("campaign_id") == "zero":
            return 0
        if not req.get("campaign_id") and req.get("trpg_scenario") == "free":
            return None  # キャンペーン無しで作れる場合（口の約束としてはありうる）
        return "choose a campaign"
    def uses_def_autosave(self, session): return False
    def list_campaigns(self, rulebook_id):
        return [{"id": "c1", "title": "First", "characters": ["char_a", "../bad", 3], "where": "s1",
                 "updated_at": "2026-12-12T10:00:00"},
                {"id": "../x", "title": "bad"}, "not a dict",
                {"id": "c2", "characters": "char_a", "updated_at": "2026-12-13T09:00:00"}]
    def start_scenarios(self, rulebook_id):
        return [{"id": "s1", "title": "Start"}, {"id": "../x"}, "not a dict", {"id": "s2"}]
    # 参加者のシートから続きものを作る（2026-12-11）。受けた中身は made に控える
    made = []
    def create_campaign(self, rulebook_id, request):
        self.made.append((rulebook_id, request))
        title = request.get("title")
        if title == "boom":
            raise RuntimeError("broken plugin")
        if title == "err":
            return {"error": "no sheet chosen"}
        if title == "bad":
            return {"campaign_id": "../x"}
        if title == "none":
            return None
        return {"campaign_id": "c2"}
def register(api):
    return S()
'''


@pytest.fixture
def books(fresh_registry, monkeypatch, tmp_path):
    _use(monkeypatch, _copy_plugin(tmp_path, _PERSISTENCE_INIT))
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "gb.json").write_text(json.dumps({"rule_system": "sample_grid"}), encoding="utf-8")
    (rules / "plain.json").write_text(json.dumps({"label": "plain"}), encoding="utf-8")
    monkeypatch.setattr(resources, "RULEBOOK_DIRS", [rules])
    monkeypatch.setattr(resources, "_external_sources", lambda: [])
    # ロビーはオンラインの卓にだけある。ここではオンラインの許可（B-022）は確かめない
    monkeypatch.setattr(resources, "online_refusal", lambda *a, **k: None)
    assert registry.get("sample_grid") is not None
    started = []
    yield started
    for sid in started:
        _sessions.pop(sid, None)


def _start(client, started, rulebook, campaign_id="", online=False):
    r = client.post("/api/session/start", json={
        "character_ids": [], "trpg_mode": True, "trpg_rulebook": rulebook,
        "campaign_id": campaign_id, "online_mode": online})
    if r.status_code == 200:
        started.append(r.json()["session_id"])
    return r


# ── 卓の作成（F9） ─────────────────────────────────────────────

def test_campaign_table_is_created_and_marked(books):
    with TestClient(app) as client:
        r = _start(client, books, "gb", "c1")
        assert r.status_code == 200, r.text
        assert _sessions[r.json()["session_id"]]["campaign_id"] == "c1"


def test_rule_system_decides_whether_a_table_can_be_created(books):
    with TestClient(app) as client:
        r = _start(client, books, "gb")
        assert r.status_code == 400 and "choose a campaign" in r.text
        assert _start(client, books, "gb", "c9").status_code == 400
    assert not books


def test_failing_check_create_refuses_the_table(books):
    with TestClient(app) as client:
        r = _start(client, books, "gb", "boom")
        assert r.status_code == 400 and "plugin_error" in r.text
    assert not books


def test_campaign_id_needs_a_rule_system_that_keeps_campaigns(books):
    with TestClient(app) as client:
        assert _start(client, books, "plain", "c1").status_code == 400
        r = client.post("/api/session/start", json={"character_ids": [], "campaign_id": "c1"})
        assert r.status_code == 400
        assert _start(client, books, "plain").status_code == 200  # 口の無い卓は今までどおり


def test_campaign_id_is_checked(books):
    with TestClient(app) as client:
        assert _start(client, books, "gb", "../c1").status_code == 400


def test_one_table_per_campaign(books):
    with TestClient(app) as client:
        assert _start(client, books, "gb", "c1").status_code == 200
        assert _start(client, books, "gb", "c1").status_code == 409
        assert _start(client, books, "gb", "c2").status_code == 200


# ── ロビー（S-312） ─────────────────────────────────────────────

def _patch(client, body, sid, host):
    return client.patch(f"/api/session/{sid}/lobby/settings", json=body,
                        headers={"Authorization": f"Bearer {host}"})


def test_lobby_cannot_change_the_rulebook_or_scenario_of_a_campaign_table(books):
    with TestClient(app) as client:
        body = _start(client, books, "gb", "c1", online=True).json()
        sid, host = body["session_id"], body["host_token"]
        r = _patch(client, {"trpg_rulebook": "plain", "topic": "t"}, sid, host)
        assert r.status_code == 409
        assert _sessions[sid]["trpg_rulebook"] == "gb" and _sessions[sid].get("topic", "") != "t"
        assert _patch(client, {"trpg_scenario": "other"}, sid, host).status_code == 409
        assert _patch(client, {"trpg_rulebook": "gb", "topic": "t"}, sid, host).status_code == 200  # 同じ値は可


def test_lobby_cannot_switch_to_a_rulebook_that_keeps_campaigns(books):
    with TestClient(app) as client:
        body = _start(client, books, "plain", online=True).json()
        sid, host = body["session_id"], body["host_token"]
        assert _patch(client, {"trpg_rulebook": "gb"}, sid, host).status_code == 409
        assert _sessions[sid]["trpg_rulebook"] == "plain"


# ── 自動保存と /load（差し込み口 10、S-310） ─────────────────────────

def test_autosave_skips_campaign_tables_and_tables_the_rule_system_keeps(books, monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "_AUTOSAVE_DIR", tmp_path / "autosave")
    with TestClient(app) as client:
        camp = _start(client, books, "gb", "c1").json()["session_id"]
        plain = _start(client, books, "plain").json()["session_id"]
    sp._autosave(camp)
    sp._autosave(plain)
    assert not (tmp_path / "autosave" / f"{camp}.json").exists()
    assert (tmp_path / "autosave" / f"{plain}.json").exists()  # 口の無い卓は今までどおり
    # 口が「載せない」と決めた卓（campaign_id が無くても）
    assert sp._uses_def_autosave({"trpg_rulebook": "gb", "trpg_rule_system": "sample_grid",
                                  "trpg_plugin_version": "0.1.0"}) is False


def test_campaign_table_is_not_restored_from_autosave(books, tmp_path):
    f = tmp_path / "x.json"
    f.write_text(json.dumps({"id": "_camp_restore", "trpg_rulebook": "gb", "campaign_id": "c1", "history": []}),
                 encoding="utf-8")
    sp._restore_one_autosave_file(f, time.time())
    assert "_camp_restore" not in _sessions
    assert f.exists()


def test_load_refuses_a_campaign_table(books, monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "_SESSION_HISTORY_DIRS", [tmp_path])
    (tmp_path / "camp.json").write_text(json.dumps({
        "metadata": {"trpg_mode": True, "trpg_rulebook": "gb", "campaign_id": "c1"}, "history": []}),
        encoding="utf-8")
    out = sp.load_session(sp.SessionLoadRequest(filename="camp.json"))
    assert "campaign" in out.get("error", "")


def test_a_campaign_table_is_not_saved_by_def(books, monkeypatch):
    """続きものの卓はルールシステムが保存する。DEF の保存は /load で戻せない記録を増やすだけ（S-310。2026-12-13:
    保存済みの一覧に開けない行が並んでいた）。画面は keeps_own_saves を見て 💾 を出さない。"""
    saved = []
    monkeypatch.setattr(sp, "save_session_mode", lambda **kw: saved.append(kw))
    with TestClient(app) as client:
        body = _start(client, books, "gb", "c1").json()
        auth = {"Authorization": f"Bearer {body['host_token']}"}
        assert client.get(f"/api/session/{body['session_id']}", headers=auth).json()["keeps_own_saves"] is True
        r = client.post(f"/api/session/{body['session_id']}/save", json={}, headers=auth)
        assert "saved by its rule system" in r.json().get("error", "")
    assert not saved


def test_saved_sessions_do_not_list_campaign_tables(monkeypatch):
    """前に保存した続きものの卓の記録は、一覧に出さない（開けないので）。ファイルは消さない。"""
    files = [{"path": "/x/camp.json", "session_id": "a", "metadata": {"campaign_id": "c1", "topic": "camp"}},
             {"path": "/x/plain.json", "session_id": "b", "metadata": {"topic": "plain"}}]
    monkeypatch.setattr(sp, "list_session_mode_files", lambda: files)
    monkeypatch.setattr(sp, "_load_session_rules", lambda: {})
    out = sp.list_saved_sessions()
    rows = out["sessions"] if isinstance(out, dict) else out
    assert [r["filename"] for r in rows] == ["plain.json"]


# ── 再開できるキャンペーンの一覧 ────────────────────────────────────

_C1 = {"id": "c1", "title": "First", "characters": ["char_a"], "where": "s1", "updated_at": "2026-12-12T10:00:00"}
_C2 = {"id": "c2", "title": "c2", "characters": [], "where": "", "updated_at": "2026-12-13T09:00:00"}


def test_campaign_listing_comes_from_the_rule_system(books):
    with TestClient(app) as client:
        assert client.get("/api/trpg/rulebooks/gb/campaigns").json() == {
            "campaigns": [_C1, _C2], "uses_campaigns": True, "can_create": True,
            "start_scenarios": [{"id": "s1", "title": "Start"}, {"id": "s2", "title": "s2"}]}
        none = {"campaigns": [], "uses_campaigns": False, "can_create": False, "start_scenarios": []}
        assert client.get("/api/trpg/rulebooks/plain/campaigns").json() == none
        assert client.get("/api/trpg/rulebooks/no_such/campaigns").json() == none


def test_all_campaigns_are_listed_newest_first_for_the_saved_list(books):
    """保存済みセッションの一覧に並べる続きもの（2026-12-13）。口を持たないルールブックは出ない。"""
    with TestClient(app) as client:
        rows = client.get("/api/trpg/campaigns").json()["campaigns"]
    assert rows == [{**_C2, "rulebook_id": "gb", "rulebook_label": "gb"},
                    {**_C1, "rulebook_id": "gb", "rulebook_label": "gb"}]


def test_long_or_odd_campaign_fields_are_cut_down(books, monkeypatch):
    system = registry.get("sample_grid")
    monkeypatch.setattr(type(system), "list_campaigns", lambda self, rb: [
        {"id": "c1", "title": "t" * 500, "characters": [f"ch{i}" for i in range(40)], "where": "w" * 500,
         "updated_at": "u" * 100}])
    with TestClient(app) as client:
        row = client.get("/api/trpg/campaigns").json()["campaigns"][0]
    assert (len(row["title"]), len(row["characters"]), len(row["where"]), len(row["updated_at"])) == (200, 16, 200, 40)


def test_a_failing_rule_system_lists_no_campaigns(books, monkeypatch):
    system = registry.get("sample_grid")
    def boom(self, rb):
        raise RuntimeError("broken plugin")
    monkeypatch.setattr(type(system), "list_campaigns", boom)
    monkeypatch.setattr(type(system), "start_scenarios", boom)
    with TestClient(app) as client:
        assert client.get("/api/trpg/campaigns").json() == {"campaigns": []}
        assert client.get("/api/trpg/rulebooks/gb/campaigns").json()["start_scenarios"] == []


def test_a_rule_system_without_create_campaign_cannot_make_one(books, monkeypatch):
    monkeypatch.delattr(type(registry.get("sample_grid")), "create_campaign")
    with TestClient(app) as client:
        assert client.get("/api/trpg/rulebooks/gb/campaigns").json()["can_create"] is False
        r = _new(client, books, "ok")
        assert r.status_code == 400 and "cannot make a new campaign" in r.text
    assert not books


# ── 参加者のシートから新しいキャンペーンを作る（2026-12-11） ─────────────────

def _new(client, started, title, *, sheets=None, campaign_id="", online=False, keeper="", scenario=""):
    r = client.post("/api/session/start", json={
        "character_ids": ["char_a", "char_b", "char_k"], "trpg_mode": True, "trpg_rulebook": "gb",
        "char_game_sheets": {"char_a": "gs", "char_b": "other"} if sheets is None else sheets,
        "keeper_char_id": keeper, "new_campaign": True, "new_campaign_title": title,
        "new_campaign_scenario": scenario,
        "campaign_id": campaign_id, "online_mode": online})
    if r.status_code == 200:
        started.append(r.json()["session_id"])
    return r


@pytest.fixture
def made(books, monkeypatch):
    """参加者のキャラクター（シートを持つ）と、作る口に渡されたものの控え。"""
    from def_kari.api.routes import session_lobby as sl
    profiles = {
        "char_a": {"name": "A", "game_rules_sheets": {"gs": {"rulebook_id": "gb", "pc": "A の PC"}}},
        "char_b": {"name": "B", "game_rules_sheets": {"other": {"rulebook_id": "gb", "pc": "B の PC"}}},
        "char_k": {"name": "K"},
    }
    monkeypatch.setattr(sl, "load_profiles", lambda: profiles)
    system = registry.get("sample_grid")
    system.made = []
    return system.made


def test_a_new_campaign_is_made_from_the_players_sheets_and_opened(books, made):
    with TestClient(app) as client:
        r = _new(client, books, "第二小隊", keeper="char_k")
        assert r.status_code == 200, r.text
        assert _sessions[r.json()["session_id"]]["campaign_id"] == "c2"
    rulebook_id, request = made[0]
    assert rulebook_id == "gb" and request["title"] == "第二小隊" and request["scenario_id"] == ""
    # キーパーは PC にならない。シートの中身は DEF が引いて渡す
    assert request["players"] == [
        {"def_character_id": "char_a", "sheet_id": "gs", "sheet": {"rulebook_id": "gb", "pc": "A の PC"}},
        {"def_character_id": "char_b", "sheet_id": "other", "sheet": {"rulebook_id": "gb", "pc": "B の PC"}}]


def test_the_chosen_start_scenario_is_passed_on(books, made):
    """ロビーの「シナリオ」の欄（2026-12-13）。名前は空でよい（名前はルールシステムが決める）。"""
    with TestClient(app) as client:
        assert _new(client, books, "", scenario="s1").status_code == 200
    assert made[0][1]["title"] == "" and made[0][1]["scenario_id"] == "s1"


def test_a_player_without_a_sheet_is_passed_on_empty(books, made):
    with TestClient(app) as client:
        _new(client, books, "err", sheets={"char_a": "gs"})
    assert made[0][1]["players"][1] == {"def_character_id": "char_b", "sheet_id": "", "sheet": {}}
    assert made[0][1]["players"][2] == {"def_character_id": "char_k", "sheet_id": "", "sheet": {}}


@pytest.mark.parametrize("title, why", [
    ("err", "The campaign could not be made: no sheet chosen"),
    ("boom", "plugin_error"),
    ("bad", "plugin_error"),
    ("none", "plugin_error"),
])
def test_a_campaign_that_could_not_be_made_opens_no_table(books, made, title, why):
    with TestClient(app) as client:
        r = _new(client, books, title)
        assert r.status_code == 400 and why in r.text
    assert not books


def test_a_new_campaign_is_not_made_together_with_a_chosen_one_or_online(books, made):
    with TestClient(app) as client:
        assert "not both" in _new(client, books, "ok", campaign_id="c1").text
        assert _new(client, books, "ok", online=True).status_code == 400
        r = client.post("/api/session/start", json={"character_ids": ["char_a"], "trpg_rulebook": "plain",
                                                     "trpg_mode": True, "new_campaign": True})
        assert r.status_code == 400 and "cannot make a new campaign" in r.text
    assert not made and not books


# ── レビュー 2026-11-22 の🟡1〜🟡4 ─────────────────────────────────

@pytest.mark.parametrize("cid", ["falsy", "zero"])
def test_check_create_values_outside_the_contract_refuse(books, cid):
    """🟡3: 作ってよいのは None と空文字だけ。False や 0 は作らない側。"""
    with TestClient(app) as client:
        r = _start(client, books, "gb", cid)
        assert r.status_code == 400 and "plugin_error" in r.text


def test_two_starts_at_once_open_one_table(books):
    """🟡1: 確かめと入れるの間に check_create が挟まっても、同じキャンペーンの卓は1つ。"""
    import threading
    system = registry.get("sample_grid")
    original = system.check_create
    both_inside = threading.Barrier(2, timeout=5)

    def slow_check(req):
        try:
            both_inside.wait()  # 2本とも口の中にいる状態を作る
        except threading.BrokenBarrierError:
            pass
        return original(req)
    system.check_create = slow_check
    codes = []
    try:
        with TestClient(app) as client:
            def run():
                codes.append(_start(client, books, "gb", "c1").status_code)
            threads = [threading.Thread(target=run) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(10)
    finally:
        del system.check_create
    assert sorted(codes) == [200, 409]
    assert sum(1 for s in _sessions.values() if s.get("campaign_id") == "c1") == 1
    from def_kari.api.routes import session_lobby
    assert session_lobby._opening_campaigns == set()


def test_a_refused_start_does_not_evict_another_table(books, monkeypatch):
    """🟡2: 卓の数が上限のときに断られる /start は、ほかの卓を追い出さない。"""
    from def_kari.api.routes import session_lobby
    evicted = []
    monkeypatch.setattr(session_lobby, "_MAX_SESSIONS", 0)
    monkeypatch.setattr(session_lobby, "_evict_oldest_session", lambda: evicted.append(1))
    with TestClient(app) as client:
        assert _start(client, books, "gb", "c9").status_code == 400
        assert _start(client, books, "gb", "../x").status_code == 400
        assert evicted == []
        assert _start(client, books, "gb", "c1").status_code == 200
        assert evicted == [1]
    assert session_lobby._opening_campaigns == set()


def test_lobby_cannot_change_the_scenario_of_a_persistence_table_without_a_campaign(books):
    """🟡4: campaign_id の無い persistence の卓でも、シナリオを変えて check_create を避けられない。"""
    with TestClient(app) as client:
        r = client.post("/api/session/start", json={
            "character_ids": [], "trpg_mode": True, "trpg_rulebook": "gb", "trpg_scenario": "free",
            "online_mode": True})
        assert r.status_code == 200, r.text
        body = r.json()
        books.append(body["session_id"])
        assert _patch(client, {"trpg_scenario": "other"}, body["session_id"], body["host_token"]).status_code == 409
        assert _sessions[body["session_id"]]["trpg_scenario"] == "free"


def test_load_refuses_tables_whose_rule_system_keeps_its_saves(books, monkeypatch, tmp_path):
    """🟡4: campaign_id の印が無くても、persistence の卓の手動の保存は /load で戻さない。"""
    monkeypatch.setattr(sp, "_SESSION_HISTORY_DIRS", [tmp_path])
    (tmp_path / "p.json").write_text(json.dumps({
        "metadata": {"trpg_mode": True, "trpg_rulebook": "gb", "trpg_rule_system": "sample_grid",
                     "trpg_plugin_version": "0.1.0"}, "history": []}), encoding="utf-8")
    out = sp.load_session(sp.SessionLoadRequest(filename="p.json"))
    assert "keeps its own saves" in out.get("error", "")
    (tmp_path / "plain.json").write_text(json.dumps({
        "metadata": {"trpg_mode": True, "trpg_rulebook": "plain"}, "history": []}), encoding="utf-8")
    out = sp.load_session(sp.SessionLoadRequest(filename="plain.json"))
    assert "session_id" in out, out  # 口の無い卓は今までどおり
    _sessions.pop(out["session_id"], None)
