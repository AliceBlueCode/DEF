"""llama.cpp の llama-server を DEF から起動・停止する（backends.start_llamacpp ほか。2026-12-19）。

llama-server は1つのプロセスで1つのモデルを読むので、モデルを替える時は止めて起動し直す。
"""
import os
import subprocess

import pytest

from def_kari import backends


@pytest.fixture
def llama(tmp_path, monkeypatch):
    """llama.cpp のフォルダ（bin/llama-server.exe）とモデルのフォルダ。サーバーは止まっている。"""
    monkeypatch.setattr(backends, "_DATA_DIR", str(tmp_path / "data"))
    root = tmp_path / "llamacpp"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "llama-server.exe").write_bytes(b"")
    models = tmp_path / "gguf"
    models.mkdir()
    for name in ("gemma-Q4_K_M.gguf", "qwen-Q8_0.gguf", "imatrix_kishin.gguf", "mmproj-F16.gguf",
                 "big-00001-of-00002.gguf", "big-00002-of-00002.gguf", "notes.txt"):
        (models / name).write_bytes(b"")
    monkeypatch.setenv("LLAMACPP_DIR", str(root))
    monkeypatch.setenv("LLAMACPP_MODELS_DIR", str(models))
    monkeypatch.setenv("LLAMACPP_URL", "http://127.0.0.1:8090/v1")
    state = {"running": False, "current": "", "popen": [], "taskkill": []}
    monkeypatch.setattr(backends, "is_llamacpp_running", lambda: state["running"])
    monkeypatch.setattr("def_kari.llm.adapters.llamacpp.get_current_model", lambda: state["current"])

    class _Proc:
        pid = 4321

    def popen(cmd, **kw):
        state["popen"].append((cmd, kw))
        return _Proc()

    def run(cmd, **kw):
        state["taskkill"].append(cmd)
        state["running"] = False
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(backends.subprocess, "Popen", popen)
    monkeypatch.setattr(backends.subprocess, "run", run)
    monkeypatch.setattr("def_kari.settings.load_settings", lambda: {})
    state["root"], state["models"] = root, models
    return state


def test_the_models_are_the_chat_ggufs_only(llama):
    assert backends.list_llamacpp_models() == ["big-00001-of-00002.gguf", "gemma-Q4_K_M.gguf", "qwen-Q8_0.gguf"]


def test_no_models_without_the_folder(llama, monkeypatch):
    monkeypatch.delenv("LLAMACPP_MODELS_DIR")
    assert backends.list_llamacpp_models() == []


def test_start_runs_the_server_with_the_model_its_name_and_the_url(llama):
    assert backends.start_llamacpp("gemma-Q4_K_M.gguf") is None
    (cmd, kw), = llama["popen"]
    assert cmd[0] == os.path.join(str(llama["root"]), "bin", "llama-server.exe")
    assert cmd[1:9] == ["-m", os.path.join(str(llama["models"]), "gemma-Q4_K_M.gguf"), "--alias", "gemma-Q4_K_M.gguf",
                        "--host", "127.0.0.1", "--port", "8090"]
    assert cmd[9:] == backends.LLAMACPP_DEFAULT_FLAGS
    if os.name == "nt":
        assert kw["creationflags"] == subprocess.CREATE_NEW_CONSOLE        # TGW と同じく窓を開く
    assert backends._read_pid(backends._pid_path("llamacpp")) == "4321"


def test_start_reads_the_flags_file(llama):
    (llama["root"] / "CMD_FLAGS.txt").write_text("# comment\n--fit on -c 16384\n\n-t 16 --jinja\n", encoding="utf-8")
    backends.start_llamacpp("gemma-Q4_K_M.gguf")
    assert llama["popen"][0][0][9:] == ["--fit", "on", "-c", "16384", "-t", "16", "--jinja"]


def test_start_takes_the_saved_model(llama, monkeypatch):
    monkeypatch.setattr("def_kari.settings.load_settings", lambda: {"llm_ext_model_llamacpp": "qwen-Q8_0.gguf"})
    assert backends.start_llamacpp() is None
    assert llama["popen"][0][0][4] == "qwen-Q8_0.gguf"


@pytest.mark.parametrize("model,said", [
    ("", "モデルが選ばれていません"),
    ("..\\..\\secret.gguf", "がありません"),         # モデルのフォルダの外は起動しない
    ("imatrix_kishin.gguf", "がありません"),
])
def test_start_refuses_without_a_model_from_the_folder(llama, model, said):
    assert said in backends.start_llamacpp(model)
    assert llama["popen"] == [] and not os.path.exists(backends._pid_path("llamacpp"))


def test_start_says_where_to_set_the_folder(llama, monkeypatch):
    monkeypatch.delenv("LLAMACPP_DIR")
    assert "LLAMACPP_DIR" in backends.start_llamacpp("gemma-Q4_K_M.gguf")


def test_start_does_nothing_when_already_running(llama):
    llama["running"] = True
    assert backends.start_llamacpp("gemma-Q4_K_M.gguf") is None and llama["popen"] == []


def test_switching_restarts_with_the_new_model(llama):
    backends.start_llamacpp("gemma-Q4_K_M.gguf")
    llama["running"], llama["current"] = True, "gemma-Q4_K_M.gguf"
    assert backends.switch_llamacpp_model("qwen-Q8_0.gguf") is None
    assert llama["taskkill"] == [["taskkill", "/F", "/T", "/PID", "4321"]]
    assert llama["popen"][-1][0][4] == "qwen-Q8_0.gguf"


def test_switching_to_the_loaded_model_does_nothing(llama):
    llama["running"], llama["current"] = True, "gemma-Q4_K_M.gguf"
    assert backends.switch_llamacpp_model("gemma-Q4_K_M.gguf") is None
    assert llama["taskkill"] == [] and llama["popen"] == []


def test_switching_leaves_a_server_started_outside_def(llama):
    llama["running"], llama["current"] = True, "gemma-Q4_K_M.gguf"     # .pid が無い = DEF の外で起動した
    assert "DEFの外で起動した" in backends.switch_llamacpp_model("qwen-Q8_0.gguf")
    assert llama["taskkill"] == [] and llama["popen"] == []


def test_switching_gives_up_when_the_server_does_not_stop(llama, monkeypatch):
    backends.start_llamacpp("gemma-Q4_K_M.gguf")
    llama["running"], llama["current"] = True, "gemma-Q4_K_M.gguf"
    monkeypatch.setattr(backends.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0))
    assert "止まりませんでした" in backends.switch_llamacpp_model("qwen-Q8_0.gguf", stop_wait_sec=0.3)
    assert len(llama["popen"]) == 1


def test_stop_leaves_a_server_started_outside_def(llama):
    assert backends.stop_llamacpp() is None and llama["taskkill"] == []


def test_auto_start_starts_llamacpp_when_it_is_the_llm(llama, monkeypatch):
    monkeypatch.setattr("def_kari.settings.load_settings", lambda: {"llm_ext_model_llamacpp": "gemma-Q4_K_M.gguf"})
    out = backends.auto_start_backends("llamacpp", tts_backend="none", t2i_backend="none")
    assert out == {"llamacpp": None} and llama["popen"][0][0][4] == "gemma-Q4_K_M.gguf"


def test_the_adapter_lists_the_loaded_model_first_then_the_folder(llama):
    from def_kari.llm.adapters import llamacpp
    llama["current"] = "qwen-Q8_0.gguf"
    assert llamacpp.list_models() == ["qwen-Q8_0.gguf", "big-00001-of-00002.gguf", "gemma-Q4_K_M.gguf"]


def test_the_settings_routes_launch_stop_and_switch_llamacpp(llama):
    from def_kari.api.routes import settings as st
    assert st.launch_backend("llamacpp") == {"status": "error", "message": backends.start_llamacpp()}
    assert st.load_llm_model("llamacpp", "gemma-Q4_K_M.gguf") == {"status": "ok"}
    assert llama["popen"][-1][0][4] == "gemma-Q4_K_M.gguf"
    assert st.stop_backend("llamacpp") == {"status": "stopped"} and llama["taskkill"]
    assert st.load_llm_model("llamacpp", "nope.gguf")["status"] == "error"


def test_the_backend_folders_have_the_models_folder(llama, monkeypatch):
    from def_kari.api.routes import settings as st
    entry = next(b for b in st.get_backend_dirs()["backends"] if b["id"] == "llamacpp")
    assert entry["models_env"] == "LLAMACPP_MODELS_DIR"
    assert st.get_backend_dirs()["values"]["LLAMACPP_MODELS_DIR"] == str(llama["models"])
    saved = {}
    monkeypatch.setattr(st, "_save_env_file", lambda values: saved.update(values))
    st.save_backend_dirs(st.SaveBackendDirsRequest(values={"LLAMACPP_MODELS_DIR": "D:/m", "EVIL": "x"}))
    assert saved == {"LLAMACPP_MODELS_DIR": "D:/m"} and os.environ["LLAMACPP_MODELS_DIR"] == "D:/m"
