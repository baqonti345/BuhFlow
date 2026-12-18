"""Автозапуск: поиск путей, conf.cfg, решение «открывать ли 1С»."""
import os
import tempfile
from pathlib import Path

os.environ.setdefault("BUH_DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("BUH_WORKER", "0")

from app import bridge, launcher  # noqa: E402


def test_find_root_walks_up(tmp_path, monkeypatch):
    monkeypatch.delenv("BUH_ROOT", raising=False)
    (tmp_path / launcher.BRIDGE_EPF).write_text("x")
    app_dir = tmp_path / "BuhFlowApp" / "dist" / "BuhFlow"
    app_dir.mkdir(parents=True)
    assert launcher.find_root(app_dir) == tmp_path


def test_find_1c_exe_picks_newest_x64(tmp_path, monkeypatch):
    monkeypatch.delenv("BUH_1C_EXE", raising=False)
    pf, pf86 = tmp_path / "pf", tmp_path / "pf86"
    for base, ver in ((pf, "8.3.22.1709"), (pf, "8.3.24.1548"), (pf86, "8.3.24.1548"), (pf86, "8.3.9.100")):
        d = base / "1cv8" / ver / "bin"
        d.mkdir(parents=True)
        (d / "1cv8.exe").write_text("")
    monkeypatch.setenv("ProgramFiles", str(pf))
    monkeypatch.setenv("ProgramFiles(x86)", str(pf86))
    monkeypatch.delenv("ProgramW6432", raising=False)
    exe = launcher.find_1c_exe()
    assert "8.3.24.1548" in str(exe) and str(pf) in str(exe)


def test_unsafe_rule_written_once(tmp_path):
    exe = tmp_path / "bin" / "1cv8.exe"
    exe.parent.mkdir()
    exe.write_text("")
    (exe.parent / "conf").mkdir()
    (exe.parent / "conf" / "conf.cfg").write_text("SystemLanguage=RU", encoding="utf-8")
    base = Path("C:/1C_TEST_BuhFlow")
    launcher.ensure_no_unsafe_prompt(exe, base)
    launcher.ensure_no_unsafe_prompt(exe, base)
    text = (exe.parent / "conf" / "conf.cfg").read_text(encoding="utf-8")
    assert text.count("DisableUnsafeActionProtection=") == 1
    assert "SystemLanguage=RU\nDisableUnsafeActionProtection=.*1C_TEST_BuhFlow.*" in text


def test_1c_not_started_when_bridge_already_online(monkeypatch):
    from app import db
    db.init()
    db.set_setting("onec", {**db.get_setting("onec"), "enabled": True, "mode": "bridge"})
    started = []
    monkeypatch.setattr(launcher, "start_bridge", lambda *a: started.append(a))
    monkeypatch.setattr(launcher, "_watch", lambda *a: None)
    bridge.hello({"base": "test"})
    try:
        launcher.ensure_1c(Path("."))
    finally:
        bridge.reset()
    assert not started
    assert launcher.state["1С"]["status"] == "ok"


def test_1c_skipped_in_odata_mode(monkeypatch):
    from app import db
    db.init()
    db.set_setting("onec", {**db.get_setting("onec"), "enabled": True, "mode": "odata"})
    monkeypatch.setattr(launcher, "start_bridge", lambda *a: (_ for _ in ()).throw(AssertionError))
    launcher.ensure_1c(Path("."))
    assert launcher.state["1С"]["status"] == "skip"


def test_1c_opens_bridge_epf(tmp_path, monkeypatch):
    from app import db
    db.init()
    db.set_setting("onec", {**db.get_setting("onec"), "enabled": True, "mode": "bridge"})
    (tmp_path / launcher.BRIDGE_EPF).write_text("")
    (tmp_path / "1Cv8.1CD").write_text("")
    exe = tmp_path / "bin" / "1cv8.exe"
    exe.parent.mkdir()
    exe.write_text("")
    calls = []

    class P:
        def poll(self):
            return None
    monkeypatch.setattr(launcher, "find_1c_exe", lambda: exe)
    monkeypatch.setattr(launcher, "_run_1c", lambda e, args, wait, timeout=0: (calls.append(args), P())[1])
    monkeypatch.setattr(launcher, "_watch", lambda *a: None)
    monkeypatch.setattr(launcher, "wait_bridge", lambda s: s > 10)  # «уже открыта?» — нет; после запуска — да
    monkeypatch.delenv("BUH_1C_BASE", raising=False)
    launcher.ensure_1c(tmp_path)
    assert len(calls) == 1
    assert calls[0].startswith(f'ENTERPRISE /F"{tmp_path}"') and f'/Execute"{tmp_path / launcher.BRIDGE_EPF}"' in calls[0]
    assert launcher.state["1С"]["status"] == "ok"
