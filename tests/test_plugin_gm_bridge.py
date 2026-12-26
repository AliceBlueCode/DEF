"""GM をサーバー側から呼ぶ卓（gm_driver。差し込み口 2）と、束の組み立ての口（prompt_context。差し込み口 3）。

手順6の5。架空のルールシステムのプラグインだけで確かめる（B-008）。
- `PluginApi.llm_chat`: 自分のルールシステムの卓だけ、役が必要、外部への送信の確かめと vram_lock を通る。
- `PluginApi.emit`: 自分のルールシステムの卓だけ。
- `/ai_keeper`: gm_driver を持つ卓では GM を呼ばない（409）。
- `build_for_gm` / `build_for_player`: prompt_context を持つ卓では口が作った束。口が失敗したら RuleSystemError。
"""

import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from def_kari.api.routes.session_plugin_bridge import PluginCallError
from def_kari.api.routes.session_state import _sessions
from def_kari.trpg import plugins, registry
from def_kari.trpg.plugins import PluginApi

SAMPLE = Path(__file__).parent / "fixtures" / "plugins" / "sample_grid"

_INIT = '''
class S:
    id = "sample_grid"
    capabilities = frozenset({{{caps}}})
    def validate_rulebook(self, d): return []
    def general_check(self, r, v, rb, **o): return {{}}
    def allowed_skills(self, rb): return frozenset()
    def dice_notation(self, rb): return "1d20"
    def build_rule_context(self, rb, sc, lang): return ""
    def check_create(self, req): return ""
    def uses_def_autosave(self, s): return False
    def list_campaigns(self, rb): return []
    def session_view(self, s, a): return {{}}
    def event_view(self, s, e, a): return e
    def history_view(self, s, a): return []
    def gm_context(self, session, lang):
        if session.get("_break"):
            raise RuntimeError("broken plugin")
        return "GM bundle " + lang
    def player_context(self, session, char_id, lang):
        if session.get("_not_text"):
            return 42
        return "PC bundle " + char_id
    def image_prompt_source(self, s): return ""
def register(api):
    return S()
'''


def _load(monkeypatch, tmp_path, caps):
    dst = tmp_path / "sample_grid"
    shutil.copytree(SAMPLE, dst)
    (dst / "sample_grid_plugin" / "__init__.py").write_text(_INIT.format(caps=caps), encoding="utf-8")
    monkeypatch.setenv("TRPG_PLUGIN_PATHS", str(dst))
    registry.load_all()
    assert registry.get("sample_grid") is not None


@pytest.fixture
def clean_registry():
    saved = dict(registry._REGISTRY)
    saved_loaded = registry._BUILTIN_LOADED
    registry._REGISTRY.clear()
    registry._BUILTIN_LOADED = False
    plugins._reset_for_tests()
    sids = []
    yield sids
    for sid in sids:
        _sessions.pop(sid, None)
    registry._REGISTRY.clear()
    registry._REGISTRY.update(saved)
    registry._BUILTIN_LOADED = saved_loaded
    plugins._reset_for_tests()
    for name in [m for m in sys.modules if m.startswith("def_trpg_plugin_")]:
        sys.modules.pop(name, None)


def _table(sids, sid, rule_system="sample_grid", **extra):
    _sessions[sid] = {"id": sid, "trpg_mode": True, "trpg_rulebook": "gb", "trpg_rule_system": rule_system,
                      "trpg_plugin_version": "0.1.0" if rule_system == "sample_grid" else "",
                      "backend": "fake_llm", "history": [], **extra}
    sids.append(sid)
    return _sessions[sid]


@pytest.fixture
def fake_backend(monkeypatch):
    from def_kari.llm import backend as llm_backend
    calls = []

    def chat(messages, model, json_mode=False, options=None):
        calls.append({"messages": messages, "json_mode": json_mode, "options": options})
        if messages and messages[-1]["content"] == "fail":
            raise RuntimeError("backend down")
        return "reply"
    monkeypatch.setitem(llm_backend.LLM_BACKENDS, "fake_llm", {"chat": chat, "list_models": lambda: []})
    return calls


def _api():
    return PluginApi("sample_grid", "0.1.0", 1, ["sample_grid"])


def _lock_is_free() -> bool:
    from def_kari.resources.vram_lock import get_vram_lock
    lock = get_vram_lock()
    if lock.acquire(timeout=0):
        lock.release()
        return True
    return False


_MSG = [{"role": "user", "content": "hi"}]


# ── llm_chat ─────────────────────────────────────────

def test_llm_chat_calls_the_table_backend_through_the_guard(clean_registry, fake_backend):
    _table(clean_registry, "_gm_t1")
    with patch("def_kari.llm.backend_guard.check") as guard:
        assert _api().llm_chat("_gm_t1", _MSG, role="gm", json_mode=True, options={"num_predict": 9}) == "reply"
    guard.assert_called_once()
    assert guard.call_args.kwargs["role"] == "gm" and guard.call_args.args[1:3] == ("llm", "fake_llm")
    assert fake_backend == [{"messages": _MSG, "json_mode": True, "options": {"num_predict": 9}}]
    assert _lock_is_free()


@pytest.mark.parametrize("role", [None, "", "narrator", "GM"])
def test_llm_chat_needs_a_known_role(clean_registry, fake_backend, role):
    _table(clean_registry, "_gm_t2")
    with pytest.raises(PluginCallError, match="role"):
        _api().llm_chat("_gm_t2", _MSG, role=role)
    assert fake_backend == []


def test_llm_chat_only_on_the_plugins_own_tables(clean_registry, fake_backend):
    _table(clean_registry, "_gm_other", rule_system="def_original")
    with pytest.raises(PluginCallError, match="does not belong"):
        _api().llm_chat("_gm_other", _MSG, role="gm")
    with pytest.raises(PluginCallError, match="not found"):
        _api().llm_chat("_gm_missing", _MSG, role="gm")
    assert fake_backend == []


def test_llm_chat_refused_by_the_guard_sends_nothing(clean_registry, fake_backend):
    from def_kari.llm import backend_guard
    _table(clean_registry, "_gm_t3")
    with patch.object(backend_guard, "check", side_effect=backend_guard.ExternalServiceRefused("closed table")):
        with pytest.raises(PluginCallError, match="closed table"):
            _api().llm_chat("_gm_t3", _MSG, role="gm")
    assert fake_backend == [] and _lock_is_free()


def test_llm_chat_failure_releases_the_lock(clean_registry, fake_backend):
    _table(clean_registry, "_gm_t4")
    with patch("def_kari.llm.backend_guard.check"):
        with pytest.raises(PluginCallError, match="backend down"):
            _api().llm_chat("_gm_t4", [{"role": "user", "content": "fail"}], role="gm")
    assert _lock_is_free()


def test_llm_chat_checks_messages(clean_registry, fake_backend):
    _table(clean_registry, "_gm_t5")
    for bad in ("text", [{"role": "user"}], [{"role": "user", "content": 3}]):
        with pytest.raises(PluginCallError, match="messages"):
            _api().llm_chat("_gm_t5", bad, role="gm")


# ── emit ─────────────────────────────────────────────

def test_emit_only_on_the_plugins_own_tables(clean_registry):
    from def_kari.gm.events import game_event_bus
    _table(clean_registry, "_gm_e1")
    _table(clean_registry, "_gm_e2", rule_system="def_original")
    _api().emit("_gm_e1", "GRID_NARRATION", {"text": "x"})
    assert game_event_bus.get_log("_gm_e1")[-1]["type"] == "GRID_NARRATION"
    with pytest.raises(PluginCallError):
        _api().emit("_gm_e2", "GRID_NARRATION", {"text": "x"})
    with pytest.raises(PluginCallError):
        _api().emit("_gm_e1", "", {})
    with pytest.raises(PluginCallError):
        _api().emit("_gm_e1", "X", "not a dict")


# ── /ai_keeper（差し込み口 2） ──────────────────────────────

def test_ai_keeper_is_not_used_on_tables_whose_gm_runs_on_the_server(clean_registry, monkeypatch, tmp_path):
    from def_kari.api.routes.session_gameplay import AIKeeperRequest, ai_keeper_narrate
    _load(monkeypatch, tmp_path, '"gm_driver", "turn_driver", "persistence"')
    _table(clean_registry, "_gm_k1")
    with patch("def_kari.api.routes.session_gameplay._gm_agent") as agent:
        with pytest.raises(HTTPException) as e:
            ai_keeper_narrate("_gm_k1", AIKeeperRequest(), {"role": "host"})
    assert e.value.status_code == 409
    agent.narrate.assert_not_called()


# ── 束（差し込み口 3） ────────────────────────────────────

def test_bundles_come_from_the_rule_system(clean_registry, monkeypatch, tmp_path):
    from def_kari.gm.context_builder import build_for_gm, build_for_player
    _load(monkeypatch, tmp_path, '"visibility", "prompt_context", "image_prompt"')
    sess = _table(clean_registry, "_gm_c1", scenes=[{"gm_notes": "hidden"}])
    assert build_for_gm({"rule_system": "sample_grid"}, None, sess, "ja") == "GM bundle ja"
    assert build_for_player("char_a", {}, {"rule_system": "sample_grid"}, None, sess, "en") == "PC bundle char_a"


def test_a_failing_bundle_stops_instead_of_falling_back(clean_registry, monkeypatch, tmp_path):
    from def_kari.gm.context_builder import build_for_gm, build_for_player
    _load(monkeypatch, tmp_path, '"visibility", "prompt_context", "image_prompt"')
    sess = _table(clean_registry, "_gm_c2", _break=True, _not_text=True)
    with pytest.raises(registry.RuleSystemError):
        build_for_gm({"rule_system": "sample_grid"}, None, sess, "ja")
    with pytest.raises(registry.RuleSystemError):
        build_for_player("char_a", {}, {"rule_system": "sample_grid"}, None, sess, "ja")


def test_llm_chat_gives_up_when_the_vram_lock_is_busy(clean_registry, fake_backend, monkeypatch):
    """🟡5 の6: 錠が取れなければ呼ばずに断る。"""
    from def_kari.api.routes import session_plugin_bridge as bridge

    class _Busy:
        def acquire(self, timeout=None):
            return False

        def release(self):
            raise AssertionError("must not release a lock it did not get")
    monkeypatch.setattr("def_kari.resources.vram_lock.get_vram_lock", lambda: _Busy())
    monkeypatch.setattr(bridge, "_VRAM_LOCK_TIMEOUT_SECONDS", 0.01)
    _table(clean_registry, "_gm_busy")
    with patch("def_kari.llm.backend_guard.check"):
        with pytest.raises(PluginCallError, match="vram_lock busy"):
            _api().llm_chat("_gm_busy", _MSG, role="gm")
    assert fake_backend == []


# ── 卓の情報（手番を自分で回す卓が、どの続きものの卓か・止まっているかを引く） ──

def test_table_info_only_on_the_plugins_own_tables(clean_registry):
    s = _table(clean_registry, "_gm_t1", campaign_id="c-1")
    _table(clean_registry, "_gm_t2", rule_system="def_original", campaign_id="c-2")
    info = _api().table_info("_gm_t1")
    assert info == {"session_id": "_gm_t1", "campaign_id": "c-1", "rulebook_id": "gb", "rule_system": "sample_grid",
                    "plugin_version": "0.1.0", "paused": False, "plugin_error": False,
                    "human_char_ids": [], "host_char_id": "", "online": False, "auto": False}
    s["ai_paused"] = True
    s["plugin_error"] = {"capability": "turn_driver"}
    assert _api().table_info("_gm_t1")["paused"] is True and _api().table_info("_gm_t1")["plugin_error"] is True
    info["campaign_id"] = "changed"   # 写しなので卓は変わらない
    assert s["campaign_id"] == "c-1"
    with pytest.raises(PluginCallError):
        _api().table_info("_gm_t2")
    with pytest.raises(PluginCallError):
        _api().table_info("_gm_none")


def test_llm_info_tells_the_backend_and_the_model_only_on_own_tables(clean_registry, monkeypatch):
    """プラグインが、どのモデルで遊んだかを記録に残せる。TGW は読み込んでいるモデルの名前。"""
    from def_kari.llm import tgw_manager
    s = _table(clean_registry, "_gm_m1")
    _table(clean_registry, "_gm_m2", rule_system="def_original")
    s["backend"] = "textgen_webui"
    monkeypatch.setattr(tgw_manager, "get_loaded_model_name", lambda: "loaded-model-q4")
    assert _api().llm_info("_gm_m1") == {"backend": "textgen_webui", "model": "loaded-model-q4"}
    monkeypatch.setattr(tgw_manager, "get_loaded_model_name", lambda: None)
    assert _api().llm_info("_gm_m1") == {"backend": "textgen_webui", "model": ""}

    def down():
        raise ConnectionError("tgw down")
    monkeypatch.setattr(tgw_manager, "get_loaded_model_name", down)
    assert _api().llm_info("_gm_m1") == {"backend": "textgen_webui", "model": ""}   # 卓は止めない
    with pytest.raises(PluginCallError):
        _api().llm_info("_gm_m2")
    with pytest.raises(PluginCallError):
        _api().llm_info("_gm_none")


def test_llm_chat_uses_the_loaded_model_profile_under_the_plugins_options(clean_registry, monkeypatch):
    """DEF の GM と同じく、モデルのプロファイル（会話の型・温度）を土台にし、プラグインの値で上書きする。"""
    from def_kari.llm import backend as llm_backend
    from def_kari.llm import tgw_manager
    from def_kari.models import registry as model_registry
    calls = []
    monkeypatch.setitem(llm_backend.LLM_BACKENDS, "textgen_webui",
                        {"chat": lambda m, model, json_mode=False, options=None: calls.append(options) or "ok",
                         "list_models": lambda: []})
    monkeypatch.setattr(tgw_manager, "get_loaded_model_name", lambda: "some-model.gguf")
    monkeypatch.setattr(model_registry, "get_llm_profile", lambda name: {
        "generation_params": {"temperature": 0.4, "instruction_template": "Mistral"}} if name == "some-model.gguf" else {})
    _table(clean_registry, "_gm_p1", backend="textgen_webui")
    with patch("def_kari.llm.backend_guard.check"):
        _api().llm_chat("_gm_p1", _MSG, role="gm", options={"num_predict": 1500, "temperature": 0.2})
    assert calls == [{"temperature": 0.2, "instruction_template": "Mistral", "num_predict": 1500}]
    monkeypatch.setattr(tgw_manager, "get_loaded_model_name", lambda: None)
    with patch("def_kari.llm.backend_guard.check"):
        _api().llm_chat("_gm_p1", _MSG, role="gm")
    assert calls[-1] == {}


# ── キーパーのバックエンドと語り口（2026-12-13 ユーザーの決定） ─────────────────

@pytest.fixture
def two_backends(monkeypatch):
    """卓のバックエンド fake_llm と、キーパーに割り当てる keeper_llm。呼ばれた方を控える。"""
    from def_kari.llm import backend as llm_backend
    used = []
    for bid in ("fake_llm", "keeper_llm"):
        monkeypatch.setitem(llm_backend.LLM_BACKENDS, bid, {
            "chat": (lambda b: lambda m, model, json_mode=False, options=None: used.append(b) or "ok")(bid),
            "list_models": lambda: []})
    return used


def test_the_gm_is_called_on_the_keepers_backend(clean_registry, two_backends):
    """GM の役だけ、キーパーに割り当てたバックエンド（AI設定）で呼ぶ。PC の役は卓のバックエンド。"""
    _table(clean_registry, "_kb1", keeper_char_id="k", char_backends={"k": "keeper_llm", "p": "fake_llm"})
    with patch("def_kari.llm.backend_guard.check") as guard:
        _api().llm_chat("_kb1", _MSG, role="gm")
        _api().llm_chat("_kb1", _MSG, role="pc")
    assert two_backends == ["keeper_llm", "fake_llm"]
    # 外部への送信の確かめも、実際に送るバックエンドで
    assert [c.args[2] for c in guard.call_args_list] == ["keeper_llm", "fake_llm"]
    assert _api().llm_info("_kb1", "gm")["backend"] == "keeper_llm"
    assert _api().llm_info("_kb1", "pc")["backend"] == "fake_llm"
    assert _api().llm_info("_kb1")["backend"] == "fake_llm"


@pytest.mark.parametrize("extra", [
    {},                                                                    # キーパーがいない
    {"keeper_char_id": "k"},                                               # 割り当てが無い
    {"keeper_char_id": "k", "char_backends": {"other": "keeper_llm"}},
    {"keeper_char_id": "k", "char_backends": {"k": "keeper_llm"}, "human_keeper": True},   # 人間のキーパー
])
def test_without_a_keepers_backend_the_gm_uses_the_tables(clean_registry, two_backends, extra):
    _table(clean_registry, "_kb2", **extra)
    with patch("def_kari.llm.backend_guard.check"):
        _api().llm_chat("_kb2", _MSG, role="gm")
    assert two_backends == ["fake_llm"]


def _profiles(monkeypatch, style):
    from def_kari import characters
    monkeypatch.setattr(characters, "load_profiles", lambda: {
        "k": {"base_profile": {"identity_prompt": "秘密の人物設定",
                              "persona_attributes": {"speech_style": style}}}})


def test_the_keepers_voice_is_only_tone_and_characteristics(clean_registry, monkeypatch):
    """地の文だけ、語り口だけ。人物設定・決まった言い回し・一人称・呼び方は渡さない。"""
    _profiles(monkeypatch, {"first_person": "私", "address_partner": "あなた", "tone": "丁寧で明るい話し方。",
                            "characteristics": ["比喩で説明する", 3, "  ", "断定しない"],
                            "openings": ["面白いですね。"], "catchphrase": ["万歳"]})
    _table(clean_registry, "_kv1", keeper_char_id="k", keeper_char_name="ケイ")
    assert _api().keeper_voice("_kv1") == {"name": "ケイ", "tone": "丁寧で明るい話し方。",
                                           "characteristics": ["比喩で説明する", "断定しない"]}


def test_a_plain_speech_style_is_the_tone_and_long_ones_are_cut(clean_registry, monkeypatch):
    _profiles(monkeypatch, "あ" * 3000)
    _table(clean_registry, "_kv2", keeper_char_id="k")
    voice = _api().keeper_voice("_kv2")
    assert voice["name"] == "k" and len(voice["tone"]) == 1000 and voice["characteristics"] == []


@pytest.mark.parametrize("extra", [{}, {"keeper_char_id": "k", "human_keeper": True}])
def test_no_voice_without_an_ai_keeper(clean_registry, monkeypatch, extra):
    _profiles(monkeypatch, {"tone": "x"})
    _table(clean_registry, "_kv3", **extra)
    assert _api().keeper_voice("_kv3") == {}


@pytest.mark.parametrize("cid, style", [
    ("k", {"first_person": "私", "catchphrase": ["万歳"]}),   # 語り口が無い
    ("nobody", {"tone": "x"}),                                # キャラクターがいない
])
def test_a_keeper_without_a_tone_gives_only_the_name(clean_registry, monkeypatch, cid, style):
    """語りの行に「GM（名前）」と出すため、名前は返す（2026-12-13）。"""
    _profiles(monkeypatch, style)
    _table(clean_registry, "_kv6", keeper_char_id=cid, keeper_char_name="ケイ")
    assert _api().keeper_voice("_kv6") == {"name": "ケイ", "tone": "", "characteristics": []}


def test_the_keepers_voice_only_on_own_tables_and_never_stops_the_table(clean_registry, monkeypatch):
    from def_kari import characters
    _table(clean_registry, "_kv4", rule_system="def_original", keeper_char_id="k")
    with pytest.raises(PluginCallError):
        _api().keeper_voice("_kv4")

    def broken():
        raise OSError("disk")
    monkeypatch.setattr(characters, "load_profiles", broken)
    _table(clean_registry, "_kv5", keeper_char_id="k")
    assert _api().keeper_voice("_kv5") == {"name": "k", "tone": "", "characteristics": []}
