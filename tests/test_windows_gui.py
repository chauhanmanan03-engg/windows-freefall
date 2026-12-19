"""Tests for the Windows desktop companion app, open_target, and Executor open_handler."""

from __future__ import annotations

import asyncio
import sys
from unittest.mock import patch

import pytest

from freefall.act.executor import Executor
from freefall.act.windows_open import open_target
from freefall.clock import SessionClock
from freefall.commands import Command


class _DummyBackend:
    def post(self, ev) -> None:
        pass


def test_executor_default_still_requires_app_client_for_open():
    ex = Executor(_DummyBackend(), SessionClock(), live=True)
    cmd = Command(verb="open", args={"text": "Notepad"}, raw='open "Notepad"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error == "open needs the Freefall app client"
    assert res.injected is False


def test_executor_with_open_handler_executes_open():
    seen = []

    def opener(name: str) -> str:
        seen.append(name)
        return "Notepad"

    ex = Executor(_DummyBackend(), SessionClock(), live=True, open_handler=opener)
    cmd = Command(verb="open", args={"text": "Notepad"}, raw='open "Notepad"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error is None
    assert res.injected is True
    assert res.opened_app == "Notepad"
    assert seen == ["Notepad"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows open_target only")
def test_open_target_rejects_unsafe_schemes_and_empty():
    with pytest.raises(ValueError):
        open_target("   ")
    with pytest.raises(ValueError):
        open_target("javascript:alert(1)")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows open_target only")
def test_open_target_opens_https_url_and_downloads_with_startfile():
    opened = []
    with patch("os.startfile", side_effect=lambda x: opened.append(x)):
        out_url = open_target("example.com")
        out_dl = open_target("Downloads")
    assert out_url == "https://example.com"
    assert out_dl.lower() == "downloads"
    assert opened[0] == "https://example.com"
    assert opened[1].lower().endswith("downloads")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI test")
def test_gui_window_and_engine_offscreen(monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtWidgets import QApplication

    from freefall.gui.app import SkydiveWindow, _format_step
    from freefall.gui.hotkeys import list_input_devices

    assert _format_step('open "Notepad"') == "Open Notepad"
    assert _format_step('type "hello"') == 'Type "hello"'
    assert isinstance(list_input_devices(), list)

    app = QApplication.instance() or QApplication([])
    assert app is not None
    win = SkydiveWindow()
    win._set_mode("dry-run")
    assert win.engine.settings.mode == "dry-run"
    win._set_mode("drive")
    assert win.engine.settings.mode == "drive"
    win.hotkeys.stop()
    win.engine.shutdown()
    win.tray.hide()
    win.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI engine test")
def test_gui_engine_runs_fake_demo_dry_run(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    cfg_file = tmp_path / "demo.toml"
    cfg_file.write_text('provider = "fake:demo"\ndecider = "local"\n', encoding="utf-8")
    monkeypatch.setenv("FREEFALL_CONFIG", str(cfg_file))

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from freefall.gui.engine import FreefallEngine

    app = QApplication.instance() or QApplication([])
    eng = FreefallEngine()
    eng.settings.speak_replies = False
    eng.settings.mode = "dry-run"
    eng.load_current_config = lambda: __import__("freefall.config", fromlist=["load_config"]).load_config(cfg_file)

    done = []
    answers = []
    eng.answer_ready.connect(lambda a: answers.append(a))
    eng.task_finished.connect(lambda ok, s: (done.append((ok, s)), app.quit()))
    QTimer.singleShot(15000, app.quit)
    eng.submit_text("hi")
    app.exec()
    eng.shutdown()
    assert done and done[0][0] is True
    assert answers


def test_smart_permissions_only_prompts_on_critical_verdicts():
    from freefall.gui.engine import _needs_user_popup
    from freefall.safety.gate import CLOSE_REASON, Verdict

    assert _needs_user_popup(Verdict("confirm", "the focused element is unknown", 0.0), True) is False
    assert _needs_user_popup(Verdict("confirm", "multiline text presses Return", 0.2), True) is False
    assert _needs_user_popup(Verdict("confirm", "deletes: shift+forwarddelete", 0.9), True) is True
    assert _needs_user_popup(Verdict("confirm", f"{CLOSE_REASON}: alt+f4", 0.5), True) is True
    assert _needs_user_popup(Verdict("confirm", "sends payment", 0.85), True) is True


def test_normalize_mic_pcm_boosts_quiet_audio_safely():
    import array

    from freefall.gui.hotkeys import normalize_mic_pcm

    quiet = array.array("h", [300, -300, 500, -500] * 10).tobytes()
    out = normalize_mic_pcm(quiet)
    out_arr = array.array("h")
    out_arr.frombytes(out)
    assert max(abs(x) for x in out_arr) > 2000


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI instant open test")
def test_gui_engine_instant_open_notepad_skips_brain(monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    opened = []
    monkeypatch.setattr("freefall.gui.engine.launch_installed_app", lambda app: (opened.append(app.name), app.name)[1])

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from freefall.gui.engine import FreefallEngine

    app = QApplication.instance() or QApplication([])
    eng = FreefallEngine()
    eng.settings.speak_replies = False
    eng.settings.mode = "drive"
    done = []
    eng.task_finished.connect(lambda ok, s: (done.append((ok, s)), app.quit()))
    QTimer.singleShot(5000, app.quit)
    eng.submit_text("Open Notepad.")
    app.exec()
    eng.shutdown()
    assert opened == ["Notepad"]
    assert done == [(True, "Opened Notepad")]


def test_resolve_open_target_prefers_windows_apps_and_asks_when_missing(monkeypatch):
    from freefall.act.windows_open import InstalledApp, _CATALOG, resolve_open_target
    from freefall.gui.engine import extract_open_query

    fake_apps = [
        InstalledApp(name="Antigravity", norm="antigravity", kind="exe", target=r"C:\Apps\Antigravity.exe"),
        InstalledApp(name="YouTube Music", norm="youtubemusic", kind="lnk", target=r"C:\Apps\YouTube Music.lnk"),
    ]
    monkeypatch.setattr(_CATALOG, "ensure_loaded", lambda include_start_apps=True: list(fake_apps))

    # Hyphenated / Hindi-mixed commands resolve directly to local Windows apps
    assert extract_open_query("anti-gravity") == "anti-gravity"
    assert extract_open_query("YouTube Music खोलो") == "YouTube Music"
    assert extract_open_query("Antigravity kholo") == "Antigravity"

    r_ag = resolve_open_target("anti-gravity")
    assert r_ag.status == "local" and r_ag.app is not None and r_ag.app.name == "Antigravity"

    r_ytm = resolve_open_target("YouTube Music")
    assert r_ytm.status == "local" and r_ytm.app is not None and r_ytm.app.name == "YouTube Music"

    # Bare "YouTube" is not an exact local app -> asks user (Windows YouTube Music vs Web youtube.com)
    r_yt = resolve_open_target("YouTube")
    assert r_yt.status == "ask"
    assert [a.name for a in r_yt.local_options] == ["YouTube Music"]
    assert r_yt.web_url == "https://www.youtube.com"
