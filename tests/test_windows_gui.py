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
