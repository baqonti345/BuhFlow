"""Автозапуск всего стенда одной кнопкой (BuhFlow.exe / START_BuhFlow.bat).

Порядок, который раньше делали руками:
  1. Ollama: запустить (если не запущена) и скачать недостающие модели.
  2. 1С: найти платформу 1cv8.exe; если базы нет — создать её из config.cf,
     заполнить тестовыми данными и провести.
  3. Разрешить базе открывать внешние обработки без вопроса «Да/Нет»
     (строка DisableUnsafeActionProtection в conf.cfg платформы, один раз).
  4. Открыть 1С сразу с обработкой «Подключение BuhFlow» (мост к BuhFlow).
  5. Следить за мостом: если окно 1С закрыли, открыть снова.

Сервер BuhFlow при этом работает как обычно (main.py). Все шаги терпят
ошибки: если что-то не вышло, программа пишет понятную причину в окно
и в «Настройки», а остальное продолжает работать.

Настройки (необязательно, в .env):
  BUH_AUTO_1C=0          — не трогать 1С (только сервер и ИИ)
  BUH_AUTO_OLLAMA=0      — не запускать Ollama
  BUH_ROOT=C:\\1C_TEST_BuhFlow   — папка стенда (ищется автоматически)
  BUH_1C_EXE=...\\1cv8.exe       — платформа 1С (ищется автоматически)
  BUH_1C_BASE=C:\\1C_TEST_BuhFlow — папка файловой базы (по умолчанию = BUH_ROOT)
  BUH_1C_USER= / BUH_1C_PASSWORD= — пользователь 1С, если в базе есть пользователи
"""
from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

from . import bridge, config

BRIDGE_EPF = "ПодключениеBuhFlow.epf"
FILL_EPF = "ЗаполнениеТестовойБазы.epf"
POST_EPF = "ПроведениеТестовойБазы.epf"
IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW

# Состояние для окна и для «Настроек»: шаг → (ok/wait/error, текст)
state: dict[str, dict] = {}
_lock = threading.Lock()
_procs: dict[str, subprocess.Popen] = {}
_stop = threading.Event()


def _flag(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip() not in ("0", "false", "no", "")


def report(step: str, status: str, text: str) -> None:
    with _lock:
        state[step] = {"status": status, "text": text, "at": time.time()}
    mark = {"ok": "✓", "wait": "…", "error": "✗", "skip": "–"}.get(status, " ")
    print(f"  [{mark}] {step}: {text}", flush=True)


# ---------------------------------------------------------------- пути

def find_root(start: Path | None = None) -> Path:
    """Папка стенда: где лежат обработки 1С / база / ollama. Ищем вверх от программы."""
    env = os.environ.get("BUH_ROOT")
    if env:
        return Path(env).resolve()
    start = (start or config.BASE_DIR).resolve()
    for p in [start, *start.parents]:
        if (p / BRIDGE_EPF).exists() or (p / "1Cv8.1CD").exists() or (p / "ollama" / "ollama.exe").exists():
            return p
    return start


def _version_key(path: str) -> tuple:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)\.(\d+)", path)
    return tuple(int(x) for x in m.groups()) if m else (0,)


def find_1c_exe() -> Path | None:
    env = os.environ.get("BUH_1C_EXE")
    if env:
        return Path(env) if Path(env).exists() else None
    found: list[str] = []
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(var)
        if base:
            found += glob.glob(os.path.join(base, "1cv8", "8.*", "bin", "1cv8.exe"))
    if not found:
        return None
    # 64-битная платформа предпочтительнее при одинаковой версии
    found.sort(key=lambda p: (_version_key(p), "x86" not in p.lower()))
    return Path(found[-1])


def find_ollama(root: Path) -> Path | None:
    candidates = [Path(os.environ["BUH_OLLAMA_EXE"])] if os.environ.get("BUH_OLLAMA_EXE") else []
    candidates += [root / "ollama" / "ollama.exe"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
    for c in candidates:
        if c.exists():
            return c
    return None


# ---------------------------------------------------------------- Ollama

def _ollama_url() -> str:
    from . import db
    return (db.get_setting("ai").get("url") or "http://127.0.0.1:11434").rstrip("/")


def _ollama_alive(url: str) -> bool:
    try:
        return httpx.get(url + "/api/tags", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


def ensure_ollama(root: Path) -> bool:
    from . import db
    ai = db.get_setting("ai")
    if (ai.get("provider") or "ollama") != "ollama":
        report("ИИ", "skip", "используется внешний ИИ, Ollama не нужна")
        return True
    url = _ollama_url()
    if not _ollama_alive(url):
        exe = find_ollama(root)
        if not exe:
            report("ИИ", "error", "Ollama не найдена: положите ollama.exe в папку ollama стенда или установите с ollama.com")
            return False
        env = dict(os.environ)
        models_dir = root / "ollama" / "models"
        if models_dir.exists():
            env["OLLAMA_MODELS"] = str(models_dir)
        env.setdefault("OLLAMA_HOST", url.split("://", 1)[-1])
        report("ИИ", "wait", "запускаю Ollama…")
        _procs["ollama"] = subprocess.Popen([str(exe), "serve"], env=env, creationflags=NO_WINDOW,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            if _ollama_alive(url):
                break
            time.sleep(0.5)
        else:
            report("ИИ", "error", "Ollama не ответила за 30 секунд")
            return False
    have = set()
    try:
        for m in httpx.get(url + "/api/tags", timeout=10).json().get("models", []):
            have.add(m.get("name", ""))
            have.add(m.get("name", "").removesuffix(":latest"))
    except (httpx.HTTPError, ValueError):
        pass
    need = [m for m in (ai.get("model"), ai.get("vision_model")) if m]
    for model in need:
        if model in have:
            continue
        report("ИИ", "wait", f"скачиваю модель {model} (один раз, несколько ГБ)…")
        if not _pull(url, model):
            report("ИИ", "error", f"не удалось скачать модель {model}, проверьте интернет")
            return False
    report("ИИ", "ok", "Ollama работает, модели: " + ", ".join(need))
    return True


def _pull(url: str, model: str) -> bool:
    import json
    last = -10
    try:
        with httpx.stream("POST", url + "/api/pull", json={"model": model, "stream": True}, timeout=None) as r:
            for line in r.iter_lines():
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    return False
                total, done = msg.get("total"), msg.get("completed")
                if total and done:
                    pct = int(done * 100 / total)
                    if pct >= last + 10:
                        last = pct
                        print(f"      {model}: {pct}%", flush=True)
                if msg.get("status") == "success":
                    return True
    except (httpx.HTTPError, ValueError):
        return False
    return True


# ---------------------------------------------------------------- 1С

def _base_arg(base: Path) -> str:
    return f'/F"{base}"'


def _auth_args() -> str:
    user = os.environ.get("BUH_1C_USER", "")
    pwd = os.environ.get("BUH_1C_PASSWORD", "")
    s = f' /N"{user}"' if user else ""
    if user and pwd:
        s += f' /P"{pwd}"'
    return s


def _run_1c(exe: Path, args: str, wait: bool, timeout: float = 3600) -> subprocess.Popen | int:
    cmd = f'"{exe}" {args}'
    proc = subprocess.Popen(cmd)  # строка, чтобы 1С получила кавычки как есть
    if not wait:
        return proc
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        return -1


def _run_epf_and_wait_log(exe: Path, base: Path, epf: Path, log: Path, what: str, timeout: float = 1800) -> bool:
    """Обработки заполнения/проведения работают при открытии и пишут журнал. Ждём журнал и закрываем 1С."""
    started = time.time()
    proc = _run_1c(exe, f'ENTERPRISE {_base_arg(base)}{_auth_args()} /Execute"{epf}" '
                        f'/DisableStartupMessages /DisableStartupDialogs', wait=False)
    while time.time() - started < timeout:
        if log.exists() and log.stat().st_mtime >= started:
            time.sleep(3)
            break
        if proc.poll() is not None:
            break
        time.sleep(2)
    else:
        report("1С", "error", f"{what}: не дождался журнала {log.name}")
    if proc.poll() is None:
        proc.terminate()
    ok = log.exists() and log.stat().st_mtime >= started
    if ok and "ОШИБКА" in log.read_text(encoding="utf-8-sig", errors="replace"):
        report("1С", "error", f"{what}: в журнале {log.name} есть ошибки, посмотрите его")
    return ok


def ensure_base(exe: Path, root: Path, base: Path) -> bool:
    if (base / "1Cv8.1CD").exists():
        report("1С", "ok", f"база найдена: {base}")
        return True
    cf = Path(os.environ.get("BUH_1C_CF", root / "config.cf"))
    if not cf.exists():
        report("1С", "error", f"в {base} нет базы 1С и нет config.cf, чтобы её создать")
        return False
    base.mkdir(parents=True, exist_ok=True)
    report("1С", "wait", "создаю базу 1С (первый запуск, 5–15 минут)…")
    if _run_1c(exe, f'CREATEINFOBASE File="{base}"', wait=True, timeout=600) != 0 or not (base / "1Cv8.1CD").exists():
        report("1С", "error", "не удалось создать базу (CREATEINFOBASE)")
        return False
    log = root / "loadcfg_log.txt"
    report("1С", "wait", "загружаю конфигурацию из config.cf…")
    code = _run_1c(exe, f'DESIGNER {_base_arg(base)} /LoadCfg "{cf}" /UpdateDBCfg '
                        f'/DisableStartupDialogs /Out "{log}"', wait=True)
    if code != 0:
        report("1С", "error", f"загрузка конфигурации завершилась с кодом {code}, см. {log.name}")
        return False
    fill, post = root / FILL_EPF, root / POST_EPF
    if fill.exists():
        report("1С", "wait", "заполняю тестовую базу (ТОО «Альфа Трейд»)…")
        _run_epf_and_wait_log(exe, base, fill, root / "fill_log.txt", "заполнение")
    if post.exists():
        report("1С", "wait", "провожу документы тестовой базы…")
        _run_epf_and_wait_log(exe, base, post, root / "post_log.txt", "проведение")
    report("1С", "ok", f"база создана: {base}")
    return True


def unsafe_rule(base: Path) -> str:
    """Регулярное выражение для строки соединения именно этой базы."""
    name = re.escape(base.name)
    return f".*{name}.*"


def ensure_no_unsafe_prompt(exe: Path, base: Path) -> None:
    """Чтобы 1С не спрашивала «Открыть внешнюю обработку? Да/Нет» при каждом запуске."""
    conf = exe.parent / "conf" / "conf.cfg"
    rule = unsafe_rule(base)
    line = f"DisableUnsafeActionProtection={rule}"
    try:
        text = conf.read_text(encoding="utf-8-sig", errors="replace") if conf.exists() else ""
    except OSError:
        text = ""
    for ln in text.splitlines():
        if ln.strip().startswith("DisableUnsafeActionProtection=") and base.name in ln:
            return
    try:
        conf.parent.mkdir(parents=True, exist_ok=True)
        with conf.open("a", encoding="utf-8") as f:
            f.write(("" if not text or text.endswith("\n") else "\n") + line + "\n")
        report("1С", "ok", "разрешил базе открывать обработку BuhFlow без вопроса")
        return
    except PermissionError:
        pass
    if not IS_WINDOWS:
        return
    # Папка платформы в Program Files: пишем с правами администратора (одно окно UAC, один раз)
    import ctypes
    report("1С", "wait", "нужны права администратора один раз — подтвердите окно Windows")
    ps = (f"Add-Content -LiteralPath '{conf}' -Encoding UTF8 -Value \"`r`n{line}\"")
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe",
                                             f'-NoProfile -WindowStyle Hidden -Command "{ps}"', None, 0)
    if rc <= 32:
        report("1С", "error", "права не выданы: 1С будет спрашивать «Да/Нет» при открытии обработки")


def start_bridge(exe: Path, base: Path, epf: Path) -> subprocess.Popen:
    report("1С", "wait", "открываю 1С с обработкой «Подключение BuhFlow»…")
    proc = _run_1c(exe, f'ENTERPRISE {_base_arg(base)}{_auth_args()} /Execute"{epf}" '
                        f'/DisableStartupMessages /DisableStartupDialogs', wait=False)
    _procs["1c"] = proc
    return proc


def wait_bridge(seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end and not _stop.is_set():
        if bridge.online():
            return True
        time.sleep(1)
    return bridge.online()


def ensure_1c(root: Path) -> None:
    from . import db
    onec = db.get_setting("onec")
    if not onec.get("enabled") or (onec.get("mode") or "odata") != "bridge":
        report("1С", "skip", "в настройках выбран не режим «через обработку» — 1С не запускаю")
        return
    if wait_bridge(6):  # обработка уже открыта вручную
        report("1С", "ok", "1С уже подключена")
        _watch(None, None, None)
        return
    exe = find_1c_exe()
    if not exe:
        report("1С", "error", "платформа 1С не найдена (C:\\Program Files\\1cv8). Укажите BUH_1C_EXE в .env")
        return
    base = Path(os.environ.get("BUH_1C_BASE", root)).resolve()
    epf = root / BRIDGE_EPF
    if not epf.exists():
        report("1С", "error", f"нет обработки {epf}")
        return
    if not ensure_base(exe, root, base):
        return
    ensure_no_unsafe_prompt(exe, base)
    start_bridge(exe, base, epf)
    if wait_bridge(180):
        report("1С", "ok", "подключена — документы будут создаваться в 1С")
    else:
        report("1С", "error", "1С открылась, но обработка не подключилась. Если 1С задала вопрос — ответьте «Да»")
    _watch(exe, base, epf)


def _watch(exe: Path | None, base: Path | None, epf: Path | None) -> None:
    """Если окно 1С с мостом закрыли — открыть снова (не чаще раза в минуту, до 5 раз подряд)."""
    def loop():
        restarts, offline_since = 0, None
        while not _stop.wait(10):
            if bridge.online():
                offline_since, restarts = None, 0
                continue
            offline_since = offline_since or time.time()
            proc = _procs.get("1c")
            alive = proc is not None and proc.poll() is None
            if exe and not alive and time.time() - offline_since > 30 and restarts < 5:
                restarts += 1
                report("1С", "wait", "окно 1С с подключением закрыто — открываю снова")
                start_bridge(exe, base, epf)
                if wait_bridge(120):
                    report("1С", "ok", "снова подключена")
                offline_since = None
            elif not exe and time.time() - offline_since > 30:
                report("1С", "error", "1С отключилась — откройте обработку «Подключение BuhFlow» или перезапустите BuhFlow")
                offline_since = time.time() + 3600  # не спамить
    threading.Thread(target=loop, name="1c-watch", daemon=True).start()


# ---------------------------------------------------------------- общий запуск

def _demo_setup(root: Path) -> None:
    """На тестовом стенде — реквизиты ТОО «Альфа Трейд», режим моста, модели и шаблон договора."""
    if not (root / FILL_EPF).exists() and not _flag("BUH_DEMO", "0"):
        return
    for mod in ("tools.demo_setup", "tools.demo_contracts"):
        try:
            __import__(mod, fromlist=["main"]).main()
        except Exception as e:  # демо-данные не должны мешать запуску
            print(f"  ({mod}: {e})")


def _wait_server(url: str, seconds: float = 30) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            httpx.get(url + "/login", timeout=2)
            return True
        except httpx.HTTPError:
            time.sleep(0.3)
    return False


def run(url: str, open_browser: bool = True) -> None:
    """Выполняется в фоне, пока main.py держит сервер."""
    root = find_root()
    try:
        if not _wait_server(url):
            report("BuhFlow", "error", "сервер не запустился")
            return
        report("BuhFlow", "ok", url)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        if _flag("BUH_AUTO_OLLAMA"):
            ensure_ollama(root)
        if _flag("BUH_AUTO_1C") and IS_WINDOWS:
            ensure_1c(root)
        print("  Всё запущено. Не закрывайте это окно.", flush=True)
    except Exception as e:
        report("Запуск", "error", f"{type(e).__name__}: {e}")


def prepare() -> None:
    """До старта сервера: демо-настройки (нужны, чтобы сразу выбрать режим 1С)."""
    _demo_setup(find_root())


def start(url: str, open_browser: bool = True) -> threading.Thread:
    t = threading.Thread(target=run, args=(url, open_browser), name="launcher", daemon=True)
    t.start()
    return t


def shutdown() -> None:
    """При закрытии BuhFlow останавливаем запущенную нами Ollama. 1С не закрываем: там может быть работа."""
    _stop.set()
    p = _procs.get("ollama")
    if p and p.poll() is None:
        p.terminate()
