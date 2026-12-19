"""バックエンド(TGW/llama.cpp/VOICEVOX/A1111)の自動起動・状態管理"""

import logging
import os
import re
import subprocess
import threading
import time
from urllib.parse import urlparse

import requests

_log = logging.getLogger("def.backends")

# --- TGW ---
TEXTGEN_WEBUI_DIR = os.environ.get("TEXTGEN_WEBUI_DIR", "")
TEXTGEN_WEBUI_URL = os.environ.get("TEXTGEN_WEBUI_URL", "http://127.0.0.1:5000/v1")

# --- VOICEVOX ---
VOICEVOX_DIR = os.environ.get("VOICEVOX_DIR", "")
VOICEVOX_URL = os.environ.get("VOICEVOX_URL", "http://127.0.0.1:50021")

# --- A1111 ---
A1111_DIR = os.environ.get("A1111_DIR", "")
A1111_URL = os.environ.get("A1111_URL", "http://localhost:7860")

# --- PIDファイル ---
_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


def _pid_path(name: str) -> str:
    os.makedirs(_DATA_DIR, exist_ok=True)
    return os.path.join(_DATA_DIR, f"{name}.pid")


# 起動から十分な時間（どのバックエンドも通常この時間内に起動し終わる想定）が
# 経っても.pidファイルが残っている場合、記録されたPIDが別プロセスに再利用
# されている可能性を疑い、生存確認（os.kill(pid, 0)）だけでは信用しない
# （2026-08-16、TODO.md「起動直後のバックエンド多重起動」対応）。
_STALE_AFTER_SEC = 600.0


def _read_pid(pid_path: str) -> str:
    """.pidファイルからPID部分のみを取り出す。`_try_claim_pid_slot`が書き込む
    `{pid}:{起動時刻}`形式・本対応以前の裸PIDのみの形式のどちらも読める。"""
    with open(pid_path) as f:
        content = f.read().strip()
    return content.split(":", 1)[0]


def _write_pid(name: str, pid: int) -> None:
    """.pidファイルに実際のプロセスIDと現在時刻を書き込む（上書き）。
    `_try_claim_pid_slot`で起動権を既に獲得済みであることが前提。"""
    with open(_pid_path(name), "w") as f:
        f.write(f"{pid}:{time.time()}")


def _atomic_link_claim(pid_path: str) -> bool:
    """一時ファイルに完全な内容（自分自身のPID＋現在時刻）を書き終えてから、
    `os.link`でその内容ごと`pid_path`へ配置する。

    2026-08-17時点の実装は「`os.open(O_CREAT|O_EXCL)`で排他新規作成→直後に
    書き込む」方式だったが、CIの並行性テストで実際にレースが再現した
    （2026-08-18、20スレッド中8個が誤って起動権を獲得）。原因は排他作成の
    成功から書き込み完了までの間、ファイルが「存在するが空」の状態になる
    一瞬の隙があり、他スレッドがそれを読むと`int("")`で例外になって
    「壊れたファイル＝古い」と誤判定し`os.remove`してしまうこと。しかも
    先着スレッドが握っているfdはunlink後も書き込み自体は成功する
    （POSIX/Windowsとも、開いたまま削除されたファイルへの書き込みは有効）
    ため、両方とも成功扱いになるという根深い競合だった。

    `os.link`は既存のファイルにのみ作用する（新規作成のための書き込み
    バッファを持たない）ため、リンク先パスが出現する瞬間には既に一時ファイル
    側で書き込みが完了している。「存在するが空」の状態そのものが発生し
    得ない設計。`os.link`はリンク先が既に存在すれば`FileExistsError`を送出する
    （Windows/POSIXとも）ため、排他性も保たれる。
    """
    tmp_path = f"{pid_path}.tmp.{os.getpid()}.{os.urandom(4).hex()}"
    try:
        with open(tmp_path, "w") as f:
            f.write(f"{os.getpid()}:{time.time()}")
        os.link(tmp_path, pid_path)
        return True
    except FileExistsError:
        return False
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _try_claim_pid_slot(name: str) -> bool:
    """バックエンド起動権を排他的に獲得する。

    従来は「.pidファイルの存在確認 → 生存確認 → 新規プロセス起動 → .pid書き込み」を
    別々のステップで行っており、(1) ほぼ同時に2箇所から呼ばれた場合に両方とも
    「起動していない」と判定して二重起動しうるTOCTOUレースと、(2) 死んだプロセスの
    .pidファイルが残ったまま、OSが同じPID番号を無関係な別プロセスに再利用すると
    `os.kill(pid, 0)`が誤って「生存している」と判定してしまう問題の、2つの構造的な
    弱点を抱えていた。

    `_atomic_link_claim`（一時ファイル＋`os.link`）で起動権を獲得する。既に
    ファイルが存在する場合は生存確認に加えて経過時間もチェックし、
    `_STALE_AFTER_SEC`を超えていれば古いとみなして道を譲らず起動権を奪い直す
    （PID再利用の誤検知を無期限には信用しない）。獲得できたファイルには
    呼び出し元自身のPID＋現在時刻が仮の値として入っている。呼び出し元は実際の
    サブプロセス起動後、`_write_pid`で本当のPIDに上書きすること。

    戻り値: 起動権を獲得できればTrue、既に他プロセスが正当に起動中/起動済みと
    みなす場合はFalse。
    """
    pid_path = _pid_path(name)
    if _atomic_link_claim(pid_path):
        return True

    is_stale = True
    try:
        with open(pid_path) as f:
            content = f.read().strip()
        parts = content.split(":", 1)
        old_pid = int(parts[0])
        launched_at = float(parts[1]) if len(parts) > 1 else 0.0
        is_alive = True
        try:
            os.kill(old_pid, 0)
        except (OSError, SystemError):
            is_alive = False
        is_stale = (not launched_at) or (time.time() - launched_at) > _STALE_AFTER_SEC
        if is_alive and not is_stale:
            return False  # 他プロセスが正当に起動中/起動済みとみなし道を譲る
    except (ValueError, OSError):
        pass  # 壊れた内容のファイル → 古いものとして扱う

    try:
        os.remove(pid_path)
    except OSError:
        pass
    return _atomic_link_claim(pid_path)  # 削除〜再作成の間に他プロセスが取得していればFalse（稀）


# ===== TGW =====

def is_tgw_running() -> bool:
    try:
        return requests.get(f"{TEXTGEN_WEBUI_URL}/models", timeout=5).status_code == 200
    except requests.RequestException:
        return False


def start_tgw() -> str | None:
    if not TEXTGEN_WEBUI_DIR:
        return "TEXTGEN_WEBUI_DIRが未設定です。.envファイルを確認してください。"
    if is_tgw_running():
        return None
    if not _try_claim_pid_slot("tgw"):
        return None
    conda_python = os.path.join(TEXTGEN_WEBUI_DIR, "installer_files", "env", "python.exe")
    server_py = os.path.join(TEXTGEN_WEBUI_DIR, "server.py")
    if not os.path.isfile(conda_python):
        os.remove(_pid_path("tgw"))
        return f"TGWのPython実行ファイルが見つかりません: {conda_python}"
    if not os.path.isfile(server_py):
        os.remove(_pid_path("tgw"))
        return f"TGWのserver.pyが見つかりません: {server_py}"
    try:
        _env = os.environ.copy()
        _env["PYTHONUTF8"] = "1"
        _env["PYTHONIOENCODING"] = "utf-8"
        _bat = os.path.join(os.path.dirname(os.path.dirname(__file__)), "_start_tgw.bat")
        _cmd = [_bat]
        _flags_path = os.path.join(TEXTGEN_WEBUI_DIR, "user_data", "CMD_FLAGS.txt")
        if os.path.isfile(_flags_path):
            with open(_flags_path, encoding="utf-8") as _ff:
                for _line in _ff:
                    _line = _line.strip()
                    if _line and not _line.startswith("#"):
                        _cmd.extend(_line.split())
        print(f"[TGW] Starting with: {' '.join(_cmd)}")
        proc = subprocess.Popen(
            _cmd,
            cwd=TEXTGEN_WEBUI_DIR,
            env=_env,
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("tgw", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(_pid_path("tgw"))
        except OSError:
            pass
        return str(exc)


def stop_tgw() -> str | None:
    pid_path = _pid_path("tgw")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== llama.cpp（llama-server） =====
# llama-server は1つのプロセスで1つのモデルを読む。モデルを替える時は止めて起動し直す（switch_llamacpp_model）。
# 置き場所は .env の LLAMACPP_DIR（llama-server.exe のあるフォルダか、その上で bin/ を持つフォルダ）、モデルは
# LLAMACPP_MODELS_DIR の .gguf、URL は LLAMACPP_URL。起動の引数は LLAMACPP_DIR/CMD_FLAGS.txt（TGW と同じ書き方。
# 無ければ LLAMACPP_DEFAULT_FLAGS）。--alias にファイル名を渡すので、プロファイルはファイル名で引ける（2026-12-19）。

LLAMACPP_DEFAULT_FLAGS = ["--fit", "on", "-c", "32768", "-fa", "on", "--jinja"]
# チャットのモデルではない .gguf（imatrix・画像の射影）と、分割したファイルの2つ目以降
_NOT_A_CHAT_MODEL = ("imatrix", "mmproj")
_SPLIT_PART = re.compile(r"-(\d{5})-of-\d{5}\.gguf$", re.IGNORECASE)


def _llamacpp_url() -> str:
    return os.environ.get("LLAMACPP_URL", "http://127.0.0.1:8080/v1").rstrip("/")


def is_llamacpp_running() -> bool:
    try:
        return requests.get(f"{_llamacpp_url()}/models", timeout=5).status_code == 200
    except requests.RequestException:
        return False


def llamacpp_server_exe() -> str:
    """llama-server の実行ファイル（見つからなければ空）。"""
    d = os.environ.get("LLAMACPP_DIR", "")
    if not d:
        return ""
    for sub in ("", "bin"):
        for name in ("llama-server.exe", "llama-server"):
            p = os.path.join(d, sub, name)
            if os.path.isfile(p):
                return p
    return ""


def list_llamacpp_models() -> list[str]:
    """LLAMACPP_MODELS_DIR にあるチャットのモデルの .gguf（ファイル名。名前の順）。"""
    d = os.environ.get("LLAMACPP_MODELS_DIR", "")
    if not d or not os.path.isdir(d):
        return []
    out = []
    for name in os.listdir(d):
        low = name.lower()
        if not low.endswith(".gguf") or any(w in low for w in _NOT_A_CHAT_MODEL):
            continue
        part = _SPLIT_PART.search(name)
        if part and part.group(1) != "00001":
            continue
        if os.path.isfile(os.path.join(d, name)):
            out.append(name)
    return sorted(out)


def _llamacpp_flags() -> list[str]:
    path = os.path.join(os.environ.get("LLAMACPP_DIR", ""), "CMD_FLAGS.txt")
    if not os.path.isfile(path):
        return list(LLAMACPP_DEFAULT_FLAGS)
    flags = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                flags.extend(line.split())
    return flags


def start_llamacpp(model: str = "") -> str | None:
    """llama-server を `model`（LLAMACPP_MODELS_DIR の .gguf のファイル名。空なら設定の llm_ext_model_llamacpp）で
    起動する。窓を開く（TGW と同じ）。成功時None、失敗時エラーメッセージ。"""
    exe = llamacpp_server_exe()
    if not exe:
        return "llama-serverが見つかりません。バックエンド設定でllama.cppのフォルダ（LLAMACPP_DIR）を指定してください。"
    if is_llamacpp_running():
        return None
    if not model:
        from def_kari.settings import load_settings
        model = load_settings().get("llm_ext_model_llamacpp", "")
    if not model:
        return "llama.cppのモデルが選ばれていません。モデルの欄で選んでください。"
    if model not in list_llamacpp_models():
        return f"モデルのフォルダ（LLAMACPP_MODELS_DIR）に {model} がありません。"
    if not _try_claim_pid_slot("llamacpp"):
        return None
    url = urlparse(_llamacpp_url())
    cmd = [exe, "-m", os.path.join(os.environ["LLAMACPP_MODELS_DIR"], model), "--alias", model,
           "--host", url.hostname or "127.0.0.1", "--port", str(url.port or 8080), *_llamacpp_flags()]
    try:
        print(f"[LLAMACPP] Starting with: {' '.join(cmd)}")
        proc = subprocess.Popen(
            cmd,
            cwd=os.path.dirname(exe),
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("llamacpp", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(_pid_path("llamacpp"))
        except OSError:
            pass
        return str(exc)


def stop_llamacpp() -> str | None:
    """DEF が起動した llama-server を止める（DEF の外で起動したものは止めない）。"""
    pid_path = _pid_path("llamacpp")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


def switch_llamacpp_model(model: str, stop_wait_sec: float = 10.0) -> str | None:
    """モデルを替える: 動いている llama-server を止めて、`model` で起動し直す。同じモデルなら何もしない。
    DEF の外で起動したもの（.pid が無い）は止めずに、理由を返す。"""
    if model not in list_llamacpp_models():
        return f"モデルのフォルダ（LLAMACPP_MODELS_DIR）に {model} がありません。"
    if is_llamacpp_running():
        from def_kari.llm.adapters.llamacpp import get_current_model
        if get_current_model() == model:
            return None
        if not os.path.exists(_pid_path("llamacpp")):
            return "DEFの外で起動したllama-serverが動いています。そちらを止めてから選び直してください。"
        err = stop_llamacpp()
        if err:
            return err
        deadline = time.time() + stop_wait_sec
        while is_llamacpp_running():
            if time.time() > deadline:
                return "llama-serverが止まりませんでした。"
            time.sleep(0.25)
    return start_llamacpp(model)


# ===== VOICEVOX =====

def is_voicevox_running() -> bool:
    url = os.environ.get("VOICEVOX_URL", VOICEVOX_URL)
    try:
        return requests.get(f"{url}/version", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def start_voicevox() -> str | None:
    vv_dir = os.environ.get("VOICEVOX_DIR", VOICEVOX_DIR)
    if not vv_dir:
        return "VOICEVOX_DIRが未設定です。バックエンド設定で場所を指定してください。"
    if is_voicevox_running():
        return None
    if not _try_claim_pid_slot("voicevox"):
        return None
    exe_path = os.path.join(vv_dir, "vv-engine", "run.exe")
    if not os.path.isfile(exe_path):
        exe_path = os.path.join(vv_dir, "VOICEVOX.exe")
    if not os.path.isfile(exe_path):
        os.remove(_pid_path("voicevox"))
        return f"VOICEVOXが見つかりません: {vv_dir}"
    try:
        from def_kari.settings import load_settings as _ls
        _cpu_mode = _ls().get("tts_voicevox_cpu_mode", False)
        _args = [exe_path] if _cpu_mode else [exe_path, "--use_gpu"]
        proc = subprocess.Popen(
            _args,
            cwd=os.path.dirname(exe_path),
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("voicevox", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(_pid_path("voicevox"))
        except OSError:
            pass
        return str(exc)


def stop_voicevox() -> str | None:
    pid_path = _pid_path("voicevox")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== VOICEVOXメモリウォッチドッグ =====
# ONNX Runtimeは推論(Run())後の未使用メモリをデフォルトではOSへ返却しない仕様で、
# VOICEVOX CORE側にもそれを解放する手段が無い（upstream issue
# VOICEVOX/voicevox_engine#1506・#513・#1691、2026-08-20時点で1年以上未解決・
# 停滞中）。開発者自身の調査でも「話者を個別アンロードしても一部はグローバルに
# 確保されたまま残る」と確認されており、確実に回収できるのはエンジンプロセスの
# 再起動のみ（実機で18.74GB→0.09GBまで回収できたことを確認済み、TODO.md参照）。
# upstream側を直せない以上、DEF側で定期的に再起動するウォッチドッグを持たせる。
# 「メモリ閾値超過」を主、「経過時間超過」を保険（閾値の見立てを外した場合の
# バックストップ）としたハイブリッド判定。生成中(vram_lock使用中)には割り込まない。
_WATCHDOG_CHECK_INTERVAL_SEC = 300.0     # 5分おきに確認
_WATCHDOG_MEMORY_THRESHOLD_MB = 4096.0   # 実測の異常値(18.74GB)より十分小さく、
                                          # 通常の複数話者ロード分よりは十分大きい値
_WATCHDOG_MAX_UPTIME_SEC = 6 * 3600.0    # 閾値未到達でもこれを超えたら保険として再起動
_WATCHDOG_RESTART_WAIT_SEC = 10.0        # stop後、ポート解放を待つ上限


def _voicevox_process_memory_mb(pid: int) -> float | None:
    """psutilが未導入・対象PIDが既に存在しない等の場合はNoneを返す(fail-open)。"""
    try:
        import psutil
        return psutil.Process(pid).memory_info().rss / (1024 * 1024)
    except Exception:
        return None


def _read_pid_and_launched_at(pid_path: str) -> tuple[int, float] | None:
    try:
        with open(pid_path) as f:
            content = f.read().strip()
        parts = content.split(":", 1)
        pid = int(parts[0])
        launched_at = float(parts[1]) if len(parts) > 1 else 0.0
        return pid, launched_at
    except (OSError, ValueError):
        return None


def check_voicevox_watchdog_once() -> str | None:
    """ウォッチドッグの1回分の判定・必要なら再起動を行う（ループ本体から
    分離、直接呼び出してのテスト用）。戻り値は再起動理由（"memory"/"uptime"）、
    再起動しなかった場合はNone。"""
    if not is_voicevox_running():
        return None
    parsed = _read_pid_and_launched_at(_pid_path("voicevox"))
    if parsed is None:
        return None
    pid, launched_at = parsed

    mem_mb = _voicevox_process_memory_mb(pid)
    uptime_sec = (time.time() - launched_at) if launched_at else 0.0
    over_memory = mem_mb is not None and mem_mb >= _WATCHDOG_MEMORY_THRESHOLD_MB
    over_uptime = uptime_sec >= _WATCHDOG_MAX_UPTIME_SEC
    if not (over_memory or over_uptime):
        return None
    reason = "memory" if over_memory else "uptime"

    from def_kari.resources.vram_lock import get_vram_lock
    _vram_lock = get_vram_lock()
    if not _vram_lock.acquire(blocking=False):
        _log.info(
            "[voicevox watchdog] restart due to %s (mem=%s, uptime=%.0fs) skipped: "
            "generation in progress, retrying next cycle",
            reason, f"{mem_mb:.0f}MB" if mem_mb is not None else "unknown", uptime_sec,
        )
        return None
    try:
        _log.info(
            "[voicevox watchdog] restarting due to %s (mem=%s, uptime=%.0fs)",
            reason, f"{mem_mb:.0f}MB" if mem_mb is not None else "unknown", uptime_sec,
        )
        err = stop_voicevox()
        if err:
            _log.info("[voicevox watchdog] stop failed: %s", err)
            return None
        for _ in range(int(_WATCHDOG_RESTART_WAIT_SEC / 0.5)):
            if not is_voicevox_running():
                break
            time.sleep(0.5)
        err = start_voicevox()
        if err:
            _log.info("[voicevox watchdog] restart failed: %s", err)
        else:
            _log.info("[voicevox watchdog] restart complete")
    finally:
        _vram_lock.release()
    return reason


def voicevox_memory_watchdog_loop() -> None:
    """デーモンスレッドから起動する常駐ループ。例外で死んで監視が止まって
    しまわないよう、1周ごとに広く例外を握りつぶす。"""
    while True:
        time.sleep(_WATCHDOG_CHECK_INTERVAL_SEC)
        try:
            check_voicevox_watchdog_once()
        except Exception as exc:
            _log.info("[voicevox watchdog] check failed: %s", exc)


# ===== A1111 =====

def is_a1111_running() -> bool:
    try:
        return requests.get(f"{A1111_URL}/sdapi/v1/sd-models", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def start_a1111() -> str | None:
    if not A1111_DIR:
        return "A1111_DIRが未設定です。.envファイルを確認してください。"
    if is_a1111_running():
        return None
    if not _try_claim_pid_slot("a1111"):
        return None
    bat_path = os.path.join(A1111_DIR, "webui-user.bat")
    if not os.path.isfile(bat_path):
        os.remove(_pid_path("a1111"))
        return f"webui-user.batが見つかりません: {bat_path}"
    env = os.environ.copy()
    env["NoDefaultCurrentDirectoryInExePath"] = "0"
    env["PATH"] = ".;" + env.get("PATH", "")
    try:
        proc = subprocess.Popen(
            ["cmd", "/k", "webui-user.bat"],
            cwd=A1111_DIR,
            env=env,
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("a1111", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(_pid_path("a1111"))
        except OSError:
            pass
        return str(exc)


def stop_a1111() -> str | None:
    pid_path = _pid_path("a1111")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== Irodori-TTS =====

IRODORI_DIR = os.environ.get("IRODORI_TTS_DIR", "")
IRODORI_URL = os.environ.get("IRODORI_TTS_URL", "http://127.0.0.1:8088")


def is_irodori_running() -> bool:
    url = os.environ.get("IRODORI_TTS_URL", IRODORI_URL)
    try:
        return requests.get(f"{url}/health", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def _log_irodori_torch_info(venv_python: str) -> None:
    """Irodori-TTSのvenvのtorchがCPU/CUDAどちらでインストールされているかをinfoログに残す。

    venvのpyproject.tomlは`uv sync --extra cu128`等のextra指定が無いと、CUDA用インデックスが
    選択されずCPU版torchが黙って解決される構成になっている（TODO.md「Irodori-TTS CUDA問題」参照）。
    CPU版そのものは誤りではない（意図的にCPU運用したい場合もある）ため、警告ではなくinfoとして
    「今どちらで動いているか」を残すだけに留める。ダウンロードを伴わない軽量チェックで、起動応答を
    遅らせないようバックグラウンドスレッドで実行し、失敗しても起動自体には影響させない。
    """
    try:
        result = subprocess.run(
            [venv_python, "-c", "import torch; print(torch.__version__, torch.cuda.is_available())"],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            version, _, cuda_available = result.stdout.strip().partition(" ")
            _log.info("Irodori-TTS: torch %s (CUDA available: %s)", version, cuda_available)
    except Exception as exc:
        _log.info("Irodori-TTS: torchのCUDA状態を確認できませんでした（%s）", exc)


def start_irodori() -> str | None:
    IRODORI_DIR = os.environ.get("IRODORI_TTS_DIR", "")
    if not IRODORI_DIR:
        return "IRODORI_TTS_DIRが未設定です。バックエンド設定で場所を指定してください。"
    if is_irodori_running():
        return None
    pid_path = _pid_path("irodori")
    if not _try_claim_pid_slot("irodori"):
        return None
    if not os.path.isdir(IRODORI_DIR):
        os.remove(pid_path)
        return f"Irodori-TTS-Serverが見つかりません: {IRODORI_DIR}"
    _venv_python = os.path.join(IRODORI_DIR, ".venv", "Scripts", "python.exe")
    if not os.path.isfile(_venv_python):
        os.remove(pid_path)
        return f"Irodori-TTS-Serverのvenvが見つかりません: {_venv_python}"
    try:
        proc = subprocess.Popen(
            [_venv_python, "-m", "irodori_openai_tts",
             "--host", "0.0.0.0", "--port", "8088"],
            cwd=IRODORI_DIR,
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("irodori", proc.pid)
        threading.Thread(
            target=_log_irodori_torch_info, args=(_venv_python,), daemon=True
        ).start()
        return None
    except Exception as exc:
        try:
            os.remove(pid_path)
        except OSError:
            pass
        return str(exc)


def stop_irodori() -> str | None:
    pid_path = _pid_path("irodori")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== Kokoro TTS =====

KOKORO_DIR = os.environ.get("KOKORO_TTS_DIR", "")
KOKORO_URL = os.environ.get("KOKORO_TTS_URL", "http://127.0.0.1:8766")


def is_kokoro_running() -> bool:
    url = os.environ.get("KOKORO_TTS_URL", KOKORO_URL)
    try:
        return requests.get(f"{url}/health", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def start_kokoro() -> str | None:
    KOKORO_DIR = os.environ.get("KOKORO_TTS_DIR", "")
    if not KOKORO_DIR:
        return "KOKORO_TTS_DIRが未設定です。バックエンド設定で場所を指定してください。"
    if is_kokoro_running():
        return None
    pid_path = _pid_path("kokoro")
    if not _try_claim_pid_slot("kokoro"):
        return None
    _venv_python = os.path.join(KOKORO_DIR, "venv", "Scripts", "python.exe")
    _server_py = os.path.join(KOKORO_DIR, "server.py")
    if not os.path.isfile(_venv_python):
        os.remove(pid_path)
        return f"Kokoro TTSのvenvが見つかりません: {_venv_python}"
    if not os.path.isfile(_server_py):
        os.remove(pid_path)
        return f"Kokoro TTSのserver.pyが見つかりません: {_server_py}"
    try:
        _env = os.environ.copy()
        _env["PYTHONUTF8"] = "1"
        _env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
        proc = subprocess.Popen(
            [_venv_python, _server_py],
            cwd=KOKORO_DIR,
            env=_env,
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("kokoro", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(pid_path)
        except OSError:
            pass
        return str(exc)


def stop_kokoro() -> str | None:
    pid_path = _pid_path("kokoro")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== ComfyUI =====

COMFYUI_DIR = os.environ.get("COMFYUI_DIR", "")
COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:8188")


def is_comfyui_running() -> bool:
    try:
        return requests.get(f"{COMFYUI_URL}/system_stats", timeout=2).status_code == 200
    except requests.RequestException:
        return False


def start_comfyui() -> str | None:
    if not COMFYUI_DIR:
        return "COMFYUI_DIRが未設定です。.envファイルを確認してください。"
    if is_comfyui_running():
        return None
    pid_path = _pid_path("comfyui")
    if not _try_claim_pid_slot("comfyui"):
        return None
    _bat = os.path.join(COMFYUI_DIR, "run_nvidia_gpu.bat")
    if not os.path.isfile(_bat):
        os.remove(pid_path)
        return f"ComfyUIの起動スクリプトが見つかりません: {_bat}"
    try:
        proc = subprocess.Popen(
            [_bat],
            cwd=COMFYUI_DIR,
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("comfyui", proc.pid)
        return None
    except Exception as exc:
        try:
            os.remove(pid_path)
        except OSError:
            pass
        return str(exc)


def stop_comfyui() -> str | None:
    pid_path = _pid_path("comfyui")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


# ===== Ollama =====

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")


def is_ollama_running() -> bool:
    url = os.environ.get("OLLAMA_URL", OLLAMA_URL)
    try:
        return requests.get(f"{url}/api/tags", timeout=3).status_code == 200
    except requests.RequestException:
        return False


def stop_ollama() -> str | None:
    pid_path = _pid_path("ollama")
    if not os.path.exists(pid_path):
        return None
    try:
        pid = _read_pid(pid_path)
        subprocess.run(["taskkill", "/F", "/T", "/PID", pid], capture_output=True, check=True)
        os.remove(pid_path)
        return None
    except Exception as exc:
        return str(exc)


def start_ollama() -> str | None:
    # 他バックエンドと異なりpidファイルガードが元々無く、素朴にis_ollama_running()
    # だけで判定していた（2026-08-16、他バックエンドと同じ保護を追加）。
    if is_ollama_running():
        return None
    if not _try_claim_pid_slot("ollama"):
        return None
    try:
        proc = subprocess.Popen(
            ["ollama", "serve"],
            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0,
        )
        _write_pid("ollama", proc.pid)
        print(f"[Ollama] Started pid={proc.pid}")
        return None
    except FileNotFoundError:
        try:
            os.remove(_pid_path("ollama"))
        except OSError:
            pass
        return "ollamaコマンドが見つかりません。Ollamaがインストールされているか確認してください。"
    except Exception as exc:
        try:
            os.remove(_pid_path("ollama"))
        except OSError:
            pass
        return str(exc)


# ===== 一括起動 =====

def auto_start_backends(llm_backend: str = "textgen_webui", tts_backend: str = "voicevox", t2i_backend: str = "a1111") -> dict[str, str | None]:
    """設定に応じて必要なバックエンドのみ自動起動する。"""
    results = {}

    if llm_backend == "textgen_webui":
        if is_tgw_running():
            results["tgw"] = None
        else:
            results["tgw"] = start_tgw()
    elif llm_backend == "llamacpp":
        if is_llamacpp_running():
            results["llamacpp"] = None
        else:
            results["llamacpp"] = start_llamacpp()

    if tts_backend == "voicevox":
        if is_voicevox_running():
            results["voicevox"] = None
        else:
            results["voicevox"] = start_voicevox()
    elif tts_backend == "irodori":
        if is_irodori_running():
            results["irodori"] = None
        else:
            results["irodori"] = start_irodori()
    elif tts_backend == "kokoro":
        if is_kokoro_running():
            results["kokoro"] = None
        else:
            results["kokoro"] = start_kokoro()

    if t2i_backend == "a1111":
        if is_a1111_running():
            results["a1111"] = None
        else:
            results["a1111"] = start_a1111()
    elif t2i_backend == "comfyui":
        if is_comfyui_running():
            results["comfyui"] = None
        else:
            results["comfyui"] = start_comfyui()

    return results
