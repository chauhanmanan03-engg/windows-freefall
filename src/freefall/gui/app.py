"""Light, aesthetic Skydive-style floating Windows Desktop Companion UI."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QLinearGradient, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..act.windows_open import list_installed_apps
from ..config import DEFAULT_KEY_ENVS, load_config
from .engine import FreefallEngine
from .hotkeys import GlobalHotkeyMonitor, MicRecorder, list_input_devices
from .overlay import OverlayCanvas, OverlayShape

WDA_EXCLUDEFROMCAPTURE = 0x00000011

_STATE_COLORS = {
    "ready": "#10B981",
    "listening": "#0EA5E9",
    "thinking": "#6366F1",
    "acting": "#F59E0B",
    "paused": "#E11D48",
    "warn": "#D97706",
    "error": "#DC2626",
}

_PROVIDER_DEFAULTS = {
    "gemini": ("gemini:gemini-3-flash-preview", "GEMINI_API_KEY"),
    "openrouter": ("openrouter:google/gemini-3.1-flash-lite", "OPENROUTER_API_KEY"),
    "openai": ("openai:gpt-5.4", "OPENAI_API_KEY"),
    "anthropic": ("anthropic:claude-haiku-5-5", "ANTHROPIC_API_KEY"),
    "ollama": ("ollama:qwen2.5vl", ""),
    "fake": ("fake:demo", ""),
}

_APP_QSS = """
QWidget {
    font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", sans-serif;
    color: #0F172A;
}
QFrame#Card {
    background-color: rgba(251, 252, 255, 248);
    border: 1px solid rgba(15, 23, 42, 0.10);
    border-radius: 20px;
}
QFrame#Pill {
    background-color: rgba(255, 255, 255, 246);
    border: 1px solid rgba(15, 23, 42, 0.12);
    border-radius: 20px;
}
QFrame#SubCard {
    background-color: #F4F6FA;
    border: 1px solid #E2E8F0;
    border-radius: 13px;
}
QFrame#AnswerCard {
    background-color: #FFFFFF;
    border: 1px solid #DCE5F2;
    border-radius: 13px;
}
QFrame#ConfirmCard {
    background-color: #FFF1F2;
    border: 1px solid #FECDD3;
    border-radius: 13px;
}
QTextEdit#AskBox {
    background-color: #FFFFFF;
    border: 1.5px solid #E2E8F0;
    border-radius: 14px;
    padding: 9px 12px;
    font-size: 13px;
    color: #0F172A;
}
QTextEdit#AskBox:focus {
    border: 1.5px solid #38BDF8;
}
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 600;
    color: #1E293B;
}
QPushButton:hover {
    background-color: #F1F5F9;
}
QPushButton#PrimaryBtn {
    background-color: #0EA5E9;
    border: 1px solid #0284C7;
    color: #FFFFFF;
}
QPushButton#PrimaryBtn:hover {
    background-color: #0284C7;
}
QPushButton#MicBtn {
    background-color: #F0F9FF;
    border: 1.5px solid #BAE6FD;
    border-radius: 20px;
    font-size: 15px;
    min-width: 40px;
    max-width: 40px;
    min-height: 40px;
    max-height: 40px;
    padding: 0px;
    color: #0284C7;
}
QPushButton#MicBtn:hover {
    background-color: #E0F2FE;
}
QPushButton#MicBtn[recording="true"] {
    background-color: #0EA5E9;
    border: 2px solid #0369A1;
    color: #FFFFFF;
}
QPushButton#AutoBtn {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 11px;
    color: #475569;
}
QPushButton#AutoBtn[active="true"] {
    background-color: #ECFDF5;
    border: 1px solid #6EE7B7;
    color: #047857;
}
QPushButton#ModeBtn {
    background-color: transparent;
    border: none;
    border-radius: 9px;
    padding: 6px 10px;
    color: #64748B;
    font-weight: 600;
}
QPushButton#ModeBtn[selected="true"] {
    background-color: #FFFFFF;
    border: 1px solid #E2E8F0;
    color: #0F172A;
}
QPushButton#TurboBtn {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    padding: 6px 10px;
    color: #64748B;
    font-weight: 700;
}
QPushButton#TurboBtn[active="true"] {
    background-color: #E0F2FE;
    border: 1px solid #38BDF8;
    color: #0369A1;
}
QPushButton#StopBtn {
    background-color: #FEF2F2;
    border: 1px solid #FCA5A5;
    color: #B91C1C;
    padding: 5px 10px;
}
QPushButton#StopBtn:hover {
    background-color: #FEE2E2;
}
QPushButton#IconBtn {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 4px 7px;
    color: #64748B;
    font-size: 13px;
}
QPushButton#IconBtn:hover {
    background-color: #E2E8F0;
    color: #0F172A;
}
QListWidget#StepsList {
    background-color: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 12px;
    padding: 4px;
    font-size: 12px;
}
QListWidget#StepsList::item {
    padding: 4px 6px;
    border-radius: 6px;
}
QProgressBar#AudioMeter {
    background-color: #E2E8F0;
    border: none;
    border-radius: 2px;
    max-height: 4px;
    min-height: 4px;
}
QProgressBar#AudioMeter::chunk {
    background-color: #0EA5E9;
    border-radius: 2px;
}
QDialog {
    background-color: #F8FAFC;
}
QLineEdit, QComboBox {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 9px;
    padding: 6px 9px;
    color: #0F172A;
}
QCheckBox {
    color: #1E293B;
    font-size: 12px;
}
"""


def _add_soft_shadow(widget: QWidget) -> None:
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(28)
    shadow.setOffset(0, 6)
    shadow.setColor(QColor(15, 23, 42, 42))
    widget.setGraphicsEffect(shadow)


def _exclude_from_capture(widget: QWidget) -> None:
    """Keep Freefall's own windows invisible to Windows screen capture."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        ctypes.WinDLL("user32", use_last_error=True).SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def _save_windows_user_env(name: str, value: str) -> None:
    """Persist an API key to HKCU\\Environment and update this process, never to project files."""
    os.environ[name] = value
    if sys.platform != "win32":
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    HWND_BROADCAST = 0xFFFF
    WM_SETTINGCHANGE = 0x001A
    ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW(
        HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", 0x0002, 1000, None
    )


def _make_tray_icon() -> QIcon:
    px = QPixmap(64, 64)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(8, 8, 56, 56)
    grad.setColorAt(0.0, QColor("#38BDF8"))
    grad.setColorAt(1.0, QColor("#2563EB"))
    p.setBrush(grad)
    p.setPen(QPen(QColor("#FFFFFF"), 3))
    p.drawEllipse(6, 6, 52, 52)
    p.setBrush(QColor("#FFFFFF"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(22, 22, 20, 20)
    p.end()
    return QIcon(px)


def _format_step(raw: str) -> str:
    s = raw.strip()
    if s.startswith("open "):
        return f"Open {s[5:].strip().strip('\"')}"
    if s.startswith("type "):
        return f"Type {s[5:].strip()}"
    if s.startswith("press "):
        return f"Press {s[6:].strip()}"
    if s.startswith("click "):
        return f"Click at ({s[6:].strip()})"
    if s.startswith("double "):
        return f"Double-click at ({s[7:].strip()})"
    if s.startswith("scroll "):
        return "Scroll screen"
    if s.startswith("move "):
        return f"Move pointer ({s[5:].strip()})"
    return s


class _AskTextEdit(QTextEdit):
    submitted = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            event.accept()
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class CompanionPill(QWidget):
    """Sleek light top-center floating pill for voice & background actions."""

    expand_requested = Signal()
    stop_requested = Signal()
    mic_toggled = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._drag_pos: QPoint | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 14)
        frame = QFrame(objectName="Pill")
        _add_soft_shadow(frame)
        outer.addWidget(frame)

        row = QHBoxLayout(frame)
        row.setContentsMargins(14, 7, 10, 7)
        row.setSpacing(8)

        self.dot = QLabel("●")
        self.dot.setStyleSheet("color: #10B981; font-size: 11px;")
        row.addWidget(self.dot)

        self.label = QLabel("Freefall · Ready")
        self.label.setStyleSheet("font-size: 12px; font-weight: 600; color: #0F172A;")
        row.addWidget(self.label)

        self.mic_btn = QPushButton("🎙")
        self.mic_btn.setObjectName("IconBtn")
        self.mic_btn.setToolTip("Speak command (Ctrl+Space or Ctrl+Shift+Space)")
        self.mic_btn.clicked.connect(self.mic_toggled.emit)
        row.addWidget(self.mic_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("StopBtn")
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        row.addWidget(self.stop_btn)

        expand_btn = QPushButton("↗")
        expand_btn.setObjectName("IconBtn")
        expand_btn.setToolTip("Open Freefall card")
        expand_btn.clicked.connect(self.expand_requested.emit)
        row.addWidget(expand_btn)

        self.adjustSize()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _exclude_from_capture(self)
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 8)

    def set_status(self, key: str, text: str, busy: bool) -> None:
        color = _STATE_COLORS.get(key, "#64748B")
        self.dot.setStyleSheet(f"color: {color}; font-size: 11px;")
        self.label.setText(f"Freefall · {text}")
        self.stop_btn.setVisible(busy)
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 8)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


class SettingsDialog(QDialog):
    """Provider, API key, microphone, speech, and permission preferences."""

    def __init__(self, parent: QWidget, engine: FreefallEngine) -> None:
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle("Freefall Settings")
        self.setMinimumWidth(410)

        cfg = load_config()
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        layout.addWidget(QLabel("AI Provider"))
        self.vendor_combo = QComboBox()
        for vendor, label in [
            ("gemini", "Google Gemini (Best & Fastest)"),
            ("openrouter", "OpenRouter"),
            ("openai", "OpenAI"),
            ("anthropic", "Anthropic Claude"),
            ("ollama", "Ollama (Local)"),
            ("fake", "Demo (Offline)"),
        ]:
            self.vendor_combo.addItem(label, vendor)
        current_vendor = cfg.provider.partition(":")[0].lower()
        idx = self.vendor_combo.findData(current_vendor)
        if idx >= 0:
            self.vendor_combo.setCurrentIndex(idx)
        layout.addWidget(self.vendor_combo)

        layout.addWidget(QLabel("Model ID (vendor:model)"))
        self.model_edit = QLineEdit(cfg.provider)
        layout.addWidget(self.model_edit)

        def on_vendor_changed() -> None:
            v = self.vendor_combo.currentData()
            default_spec, key_name = _PROVIDER_DEFAULTS.get(v, ("", ""))
            if default_spec:
                self.model_edit.setText(default_spec)
            self.key_label.setText(
                f"API Key ({key_name} — saved securely in Windows User env)" if key_name else "No API key needed"
            )
            self.key_edit.setEnabled(bool(key_name))
            self.key_edit.clear()
            if key_name and os.environ.get(key_name):
                self.key_edit.setPlaceholderText("Saved (leave blank to keep current key)")
            else:
                self.key_edit.setPlaceholderText("Paste API key...")

        self.key_label = QLabel("API Key")
        layout.addWidget(self.key_label)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.key_edit)
        self.vendor_combo.currentIndexChanged.connect(on_vendor_changed)
        on_vendor_changed()
        self.model_edit.setText(cfg.provider)

        layout.addWidget(QLabel("Microphone Input"))
        self.mic_combo = QComboBox()
        for dev_id, dev_name in list_input_devices():
            self.mic_combo.addItem(dev_name, dev_id)
        mic_idx = self.mic_combo.findData(engine.settings.mic_device)
        if mic_idx >= 0:
            self.mic_combo.setCurrentIndex(mic_idx)
        layout.addWidget(self.mic_combo)

        layout.addWidget(QLabel("Voice Recognition (Speech-to-Text)"))
        self.stt_combo = QComboBox()
        for spec, label in [
            ("gemini:gemini-transcribe-1", "Gemini Transcribe 1 (Fastest — English, Hindi & 100+ languages)"),
            ("gemini:gemini-3.1-flash-lite", "Gemini 3.1 Flash Lite (Multilingual)"),
            ("parakeet:v3", "Offline Parakeet v3 (local on laptop)"),
            ("whisper:small", "Offline Whisper Small (local on laptop)"),
            ("openai:gpt-4o-mini-transcribe", "OpenAI Whisper API"),
        ]:
            self.stt_combo.addItem(label, spec)
        stt_idx = self.stt_combo.findData(cfg.stt)
        if stt_idx >= 0:
            self.stt_combo.setCurrentIndex(stt_idx)
        layout.addWidget(self.stt_combo)

        self.speak_chk = QCheckBox("Speak answers aloud (Windows Voice)")
        self.speak_chk.setChecked(engine.settings.speak_replies)
        layout.addWidget(self.speak_chk)

        self.turbo_chk = QCheckBox("Turbo mode (fastest — zero permission popups, minimal latency)")
        self.turbo_chk.setChecked(engine.settings.turbo)
        layout.addWidget(self.turbo_chk)

        self.ptt_chk = QCheckBox("Global voice shortcuts (Hold Ctrl+Space, or tap Ctrl+Shift+Space)")
        self.ptt_chk.setChecked(engine.settings.ptt_hotkey)
        layout.addWidget(self.ptt_chk)

        local_count = len(list_installed_apps(limit=200)) if sys.platform == "win32" else 0
        if local_count:
            apps_info = QLabel(f"Indexed {local_count} local Windows apps (local-first launch enabled)")
            apps_info.setStyleSheet("color: #0369A1; font-size: 11px;")
            layout.addWidget(apps_info)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setObjectName("PrimaryBtn")
        save.clicked.connect(self._save)
        btns.addWidget(cancel)
        btns.addWidget(save)
        layout.addLayout(btns)

    def _save(self) -> None:
        vendor = str(self.vendor_combo.currentData())
        model = self.model_edit.text().strip() or _PROVIDER_DEFAULTS[vendor][0]
        stt = str(self.stt_combo.currentData())

        key_val = self.key_edit.text().strip()
        env_names = DEFAULT_KEY_ENVS.get(vendor, [])
        if key_val and env_names:
            _save_windows_user_env(env_names[0], key_val)

        cfg_dir = Path.home() / ".config" / "freefall"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        # Keep decider = "local" (0 ms) so routine actions never lag or over-prompt.
        (cfg_dir / "config.toml").write_text(
            f'provider = "{model}"\ndecider = "local"\nstt = "{stt}"\n',
            encoding="utf-8",
        )

        self.engine.settings.speak_replies = self.speak_chk.isChecked()
        self.engine.settings.turbo = self.turbo_chk.isChecked()
        self.engine.settings.smart_permissions = False
        self.engine.settings.ptt_hotkey = self.ptt_chk.isChecked()
        self.engine.settings.mic_device = self.mic_combo.currentData()
        self.engine.reload_status()
        self.accept()


class SkydiveWindow(QWidget):
    """Light frosted Skydive-style Freefall companion window."""

    _ptt_down_sig = Signal()
    _ptt_up_sig = Signal()
    _quick_voice_sig = Signal()
    _esc_twice_sig = Signal()
    _level_sig = Signal(float)

    def __init__(self, start_in_tray: bool = False) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(416)

        self._drag_pos: QPoint | None = None
        self._busy = False
        self._pending_confirm_id: str | None = None
        self._pending_open_id: str | None = None
        self._started_from_hidden = start_in_tray
        self._pill_hide_timer = QTimer(self)
        self._pill_hide_timer.setSingleShot(True)
        self._pill_hide_timer.timeout.connect(self._auto_hide_pill)

        self.engine = FreefallEngine()
        self.recorder = MicRecorder()
        self.recorder.on_level = lambda lvl: self._level_sig.emit(lvl)
        self.pill = CompanionPill()
        self.overlay = OverlayCanvas()
        self.hotkeys = GlobalHotkeyMonitor(
            on_ptt_down=self._ptt_down_sig.emit,
            on_ptt_up=self._ptt_up_sig.emit,
            on_quick_voice=self._quick_voice_sig.emit,
            on_escape_twice=self._esc_twice_sig.emit,
            ptt_enabled=True,
        )

        self._build_ui()
        self._wire_signals()
        self._setup_tray()

        self.hotkeys.start()
        self.engine.reload_status()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 16)

        card = QFrame(objectName="Card")
        _add_soft_shadow(card)
        outer.addWidget(card)
        root = QVBoxLayout(card)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(7)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet("color: #10B981; font-size: 12px;")
        hdr.addWidget(self.status_dot)

        title = QLabel("Freefall")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #0F172A;")
        hdr.addWidget(title)

        self.status_lbl = QLabel("Ready")
        self.status_lbl.setStyleSheet("color: #64748B; font-size: 12px; font-weight: 500;")
        hdr.addWidget(self.status_lbl)
        hdr.addStretch(1)

        self.model_badge = QLabel("Gemini 3.1")
        self.model_badge.setStyleSheet(
            "background-color: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 9px; "
            "padding: 2px 9px; font-size: 11px; font-weight: 600; color: #1D4ED8;"
        )
        hdr.addWidget(self.model_badge)

        settings_btn = QPushButton("⚙")
        settings_btn.setObjectName("IconBtn")
        settings_btn.setToolTip("Settings")
        settings_btn.clicked.connect(self._open_settings)
        hdr.addWidget(settings_btn)

        collapse_btn = QPushButton("—")
        collapse_btn.setObjectName("IconBtn")
        collapse_btn.setToolTip("Switch to compact top pill")
        collapse_btn.clicked.connect(self._collapse_to_pill)
        hdr.addWidget(collapse_btn)

        hide_btn = QPushButton("×")
        hide_btn.setObjectName("IconBtn")
        hide_btn.setToolTip("Minimize to System Tray (Ctrl+Space still works!)")
        hide_btn.clicked.connect(self._hide_to_tray)
        hdr.addWidget(hide_btn)
        root.addLayout(hdr)

        # Prompt + Mic row
        ask_row = QHBoxLayout()
        ask_row.setSpacing(8)
        self.ask_box = _AskTextEdit()
        self.ask_box.setObjectName("AskBox")
        self.ask_box.setPlaceholderText("Ask or say: 'Visual Studio Code खोल दो', 'YouTube पे Venom Stack चलाओ'...")
        self.ask_box.setFixedHeight(58)
        self.ask_box.submitted.connect(self._on_submit_text)
        ask_row.addWidget(self.ask_box, 1)

        mic_col = QVBoxLayout()
        mic_col.setSpacing(5)
        self.mic_btn = QPushButton("🎙")
        self.mic_btn.setObjectName("MicBtn")
        self.mic_btn.setProperty("recording", "false")
        self.mic_btn.setToolTip("Click to Speak (or Hold Ctrl+Space / Tap Ctrl+Shift+Space anywhere)")
        self.mic_btn.clicked.connect(self._toggle_mic_click)
        mic_col.addWidget(self.mic_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        self.send_btn = QPushButton("Run")
        self.send_btn.setObjectName("PrimaryBtn")
        self.send_btn.setFixedWidth(48)
        self.send_btn.clicked.connect(self._on_submit_text)
        mic_col.addWidget(self.send_btn)
        ask_row.addLayout(mic_col)
        root.addLayout(ask_row)

        # Live voice meter
        self.audio_meter = QProgressBar()
        self.audio_meter.setObjectName("AudioMeter")
        self.audio_meter.setRange(0, 100)
        self.audio_meter.setValue(0)
        self.audio_meter.setTextVisible(False)
        root.addWidget(self.audio_meter)

        # Shortcut + Auto Voice row
        voice_bar = QHBoxLayout()
        voice_bar.setSpacing(6)
        hint = QLabel("Hold <b>Ctrl+Space</b> · Tap <b>Ctrl+Shift+Space</b> · <b>Esc×2</b> Stop")
        hint.setStyleSheet("color: #64748B; font-size: 11px;")
        voice_bar.addWidget(hint)
        voice_bar.addStretch(1)

        self.auto_btn = QPushButton("Auto Voice: Off")
        self.auto_btn.setObjectName("AutoBtn")
        self.auto_btn.setCheckable(True)
        self.auto_btn.setProperty("active", "false")
        self.auto_btn.setToolTip("Listen continuously hands-free without pressing any hotkey")
        self.auto_btn.toggled.connect(self._on_handsfree_toggled)
        voice_bar.addWidget(self.auto_btn)
        root.addLayout(voice_bar)

        # Mode segmented bar
        mode_frame = QFrame(objectName="SubCard")
        mode_row = QHBoxLayout(mode_frame)
        mode_row.setContentsMargins(4, 4, 4, 4)
        mode_row.setSpacing(4)
        self._mode_buttons: dict[str, QPushButton] = {}
        for mode_key, label in [
            ("drive", "Act"),
            ("dry-run", "Preview"),
            ("guide", "Guide"),
        ]:
            btn = QPushButton(label)
            btn.setObjectName("ModeBtn")
            btn.setProperty("selected", "true" if mode_key == "drive" else "false")
            btn.clicked.connect(lambda _=False, m=mode_key: self._set_mode(m))
            mode_row.addWidget(btn, 1)
            self._mode_buttons[mode_key] = btn

        self.turbo_btn = QPushButton("⚡ Turbo")
        self.turbo_btn.setObjectName("TurboBtn")
        self.turbo_btn.setCheckable(True)
        self.turbo_btn.setChecked(True)
        self.turbo_btn.setProperty("active", "true")
        self.turbo_btn.setToolTip("Turbo mode: fastest Skydive execution with zero confirmation popups")
        self.turbo_btn.toggled.connect(self._on_turbo_toggled)
        mode_row.addWidget(self.turbo_btn, 1)
        root.addWidget(mode_frame)

        # Inline critical-only confirmation card
        self.confirm_card = QFrame(objectName="ConfirmCard")
        self.confirm_card.setVisible(False)
        c_layout = QVBoxLayout(self.confirm_card)
        c_layout.setContentsMargins(12, 9, 12, 9)
        c_layout.setSpacing(6)
        self.confirm_title = QLabel("Allow critical action?")
        self.confirm_title.setStyleSheet("font-weight: 700; font-size: 12px; color: #9F1239;")
        self.confirm_title.setWordWrap(True)
        c_layout.addWidget(self.confirm_title)
        self.confirm_reason = QLabel("")
        self.confirm_reason.setStyleSheet("font-size: 11px; color: #4C0519;")
        self.confirm_reason.setWordWrap(True)
        c_layout.addWidget(self.confirm_reason)
        c_btns = QHBoxLayout()
        c_btns.addStretch(1)
        deny_btn = QPushButton("Cancel")
        deny_btn.clicked.connect(lambda: self._answer_confirm(False))
        allow_btn = QPushButton("Allow")
        allow_btn.setObjectName("PrimaryBtn")
        allow_btn.clicked.connect(lambda: self._answer_confirm(True))
        c_btns.addWidget(deny_btn)
        c_btns.addWidget(allow_btn)
        c_layout.addLayout(c_btns)
        root.addWidget(self.confirm_card)

        # Inline Windows-vs-Web open choice card
        self.open_choice_card = QFrame(objectName="SubCard")
        self.open_choice_card.setVisible(False)
        oc_layout = QVBoxLayout(self.open_choice_card)
        oc_layout.setContentsMargins(12, 9, 12, 9)
        oc_layout.setSpacing(6)
        self.open_choice_title = QLabel("App not found locally — choose where to open:")
        self.open_choice_title.setStyleSheet("font-weight: 700; font-size: 12px; color: #0F172A;")
        self.open_choice_title.setWordWrap(True)
        oc_layout.addWidget(self.open_choice_title)
        self.open_choice_btns = QVBoxLayout()
        self.open_choice_btns.setSpacing(5)
        oc_layout.addLayout(self.open_choice_btns)
        root.addWidget(self.open_choice_card)

        # Answer card
        self.answer_card = QFrame(objectName="AnswerCard")
        self.answer_card.setVisible(False)
        a_layout = QVBoxLayout(self.answer_card)
        a_layout.setContentsMargins(12, 9, 12, 9)
        self.answer_lbl = QLabel("")
        self.answer_lbl.setWordWrap(True)
        self.answer_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer_lbl.setStyleSheet("font-size: 12.5px; color: #0F172A;")
        a_layout.addWidget(self.answer_lbl)
        root.addWidget(self.answer_card)

        # Steps feed
        self.steps_list = QListWidget()
        self.steps_list.setObjectName("StepsList")
        self.steps_list.setFixedHeight(112)
        self.steps_list.setVisible(False)
        root.addWidget(self.steps_list)

        # Footer (only shown when running or feed has items)
        self.footer_widget = QWidget()
        self.footer_widget.setVisible(False)
        foot = QHBoxLayout(self.footer_widget)
        foot.setContentsMargins(0, 0, 0, 0)
        self.stop_btn = QPushButton("Stop (Esc ×2)")
        self.stop_btn.setObjectName("StopBtn")
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._on_stop)
        foot.addWidget(self.stop_btn)
        foot.addStretch(1)
        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("IconBtn")
        clear_btn.clicked.connect(self._clear_feed)
        foot.addWidget(clear_btn)
        root.addWidget(self.footer_widget)

        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape_key)

    def _wire_signals(self) -> None:
        self._ptt_down_sig.connect(self._on_ptt_down)
        self._ptt_up_sig.connect(self._on_ptt_up)
        self._quick_voice_sig.connect(self._on_quick_voice)
        self._esc_twice_sig.connect(self._on_stop)
        self._level_sig.connect(self._on_audio_level)

        self.engine.status_changed.connect(self._on_status_changed)
        self.engine.transcript_ready.connect(self._on_transcript)
        self.engine.step_added.connect(self._on_step)
        self.engine.answer_ready.connect(self._on_answer)
        self.engine.confirm_requested.connect(self._on_confirm_requested)
        self.engine.open_choice_requested.connect(self._on_open_choice_requested)
        self.engine.overlay_event.connect(self._on_overlay_event)
        self.engine.task_finished.connect(self._on_task_finished)
        self.engine.audio_level.connect(self._on_audio_level)
        self.engine.config_updated.connect(self._on_config_updated)

        self.pill.expand_requested.connect(self._expand_from_pill)
        self.pill.stop_requested.connect(self._on_stop)
        self.pill.mic_toggled.connect(self._on_quick_voice)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_tray_icon(), self)
        self.tray.setToolTip("Freefall — Hold Ctrl+Space or Tap Ctrl+Shift+Space to talk")
        menu = QMenu()
        act_show = QAction("Open Freefall", self)
        act_show.triggered.connect(self._expand_from_pill)
        act_voice = QAction("Speak Command (Ctrl+Shift+Space)", self)
        act_voice.triggered.connect(self._on_quick_voice)
        act_settings = QAction("Settings", self)
        act_settings.triggered.connect(self._open_settings)
        act_quit = QAction("Quit Freefall", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_voice)
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible():
                self._hide_to_tray()
            else:
                self._expand_from_pill()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        _exclude_from_capture(self)
        screen = QApplication.primaryScreen()
        if screen is not None and not self.property("_placed"):
            self.setProperty("_placed", True)
            geo = screen.availableGeometry()
            self.adjustSize()
            self.move(geo.right() - self.width() - 22, geo.bottom() - self.height() - 22)

    def _set_mode(self, mode: str) -> None:
        self.engine.settings.mode = mode
        for key, btn in self._mode_buttons.items():
            btn.setProperty("selected", "true" if key == mode else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _on_config_updated(self, provider: str, _stt: str) -> None:
        short = provider.split(":", 1)[-1]
        if len(short) > 22:
            short = short[:20] + "…"
        self.model_badge.setText(short)
        self.hotkeys.ptt_enabled = self.engine.settings.ptt_hotkey

    def _on_status_changed(self, key: str, label: str) -> None:
        color = _STATE_COLORS.get(key, "#64748B")
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.status_lbl.setText(label)
        busy = key in {"thinking", "acting", "paused"}
        self._busy = busy
        self.stop_btn.setVisible(busy)
        self.footer_widget.setVisible(busy or self.steps_list.isVisible())
        self.pill.set_status(key, label, busy)
        if key == "acting" and self.isVisible():
            self._started_from_hidden = False
            self.hide()
            self.pill.show()

    def _on_audio_level(self, level: float) -> None:
        self.audio_meter.setValue(int(max(0.0, min(1.0, level)) * 100))

    def _on_ptt_down(self) -> None:
        if self.recorder.recording or self.auto_btn.isChecked():
            return
        self._pill_hide_timer.stop()
        self._started_from_hidden = not self.isVisible()
        self.engine.prewarm()
        try:
            self.recorder.start(device=self.engine.settings.mic_device)
            self._set_mic_visual(True)
            self._on_status_changed("listening", "Listening (release to run)...")
            if self._started_from_hidden:
                self.pill.show()
        except Exception as exc:
            self._add_step_item(f"✕ Mic unavailable: {exc}", "#DC2626")

    def _on_ptt_up(self) -> None:
        if not self.recorder.recording:
            return
        pcm, rate = self.recorder.stop()
        self._set_mic_visual(False)
        self._clear_feed_for_new_run()
        self.engine.submit_audio(pcm, rate)

    def _on_quick_voice(self) -> None:
        if self.recorder.recording:
            self._on_ptt_up()
            return
        self._pill_hide_timer.stop()
        self._started_from_hidden = not self.isVisible()
        if self._started_from_hidden:
            self.pill.show()
        self._clear_feed_for_new_run()
        self.engine.start_quick_voice()

    def _toggle_mic_click(self) -> None:
        if self.recorder.recording:
            self._on_ptt_up()
        else:
            if self.auto_btn.isChecked():
                self.auto_btn.setChecked(False)
            self._on_quick_voice()

    def _set_mic_visual(self, active: bool) -> None:
        self.mic_btn.setProperty("recording", "true" if active else "false")
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)
        if not active:
            self.audio_meter.setValue(0)

    def _on_handsfree_toggled(self, checked: bool) -> None:
        self.auto_btn.setText("Auto Voice: On" if checked else "Auto Voice: Off")
        self.auto_btn.setProperty("active", "true" if checked else "false")
        self.auto_btn.style().unpolish(self.auto_btn)
        self.auto_btn.style().polish(self.auto_btn)
        self.engine.set_handsfree(checked)

    def _on_turbo_toggled(self, checked: bool) -> None:
        self.turbo_btn.setProperty("active", "true" if checked else "false")
        self.turbo_btn.style().unpolish(self.turbo_btn)
        self.turbo_btn.style().polish(self.turbo_btn)
        self.engine.settings.turbo = checked
        self.engine.settings.smart_permissions = False

    def _on_submit_text(self) -> None:
        text = self.ask_box.toPlainText().strip()
        if not text:
            return
        self._started_from_hidden = False
        self._clear_feed_for_new_run()
        self._add_step_item(f"You: {text}", "#0284C7")
        self.ask_box.clear()
        self.engine.submit_text(text)

    def _on_transcript(self, text: str) -> None:
        self.ask_box.setPlainText(text)
        self._add_step_item(f"🎙 You: {text}", "#0369A1")

    def _on_step(self, kind: str, msg: str, status: str) -> None:
        if kind == "step":
            self._add_step_item(f"▸ {_format_step(msg)}", "#1E293B")
        elif kind == "preview":
            self._add_step_item(f"  would run: {msg}", "#64748B")
        elif kind in {"error", "stop"}:
            self._add_step_item(f"✕ {msg}", "#DC2626")
        else:
            self._add_step_item(msg, "#475569")

    def _on_answer(self, text: str) -> None:
        self.answer_lbl.setText(text)
        self.answer_card.setVisible(True)
        self.adjustSize()

    def _on_confirm_requested(self, req_id: str, cmd_desc: str, reason: str) -> None:
        self._pending_confirm_id = req_id
        self.confirm_title.setText(f"Allow critical action: {cmd_desc}?")
        self.confirm_reason.setText(reason)
        self.confirm_card.setVisible(True)
        self._expand_from_pill()
        self.raise_()
        self.activateWindow()

    def _answer_confirm(self, allow: bool) -> None:
        req_id = self._pending_confirm_id
        self._pending_confirm_id = None
        self.confirm_card.setVisible(False)
        self.adjustSize()
        if req_id:
            self.engine.answer_confirmation(req_id, allow)

    def _on_open_choice_requested(self, req_id: str, query: str, local_options: object, web_url: str) -> None:
        self._pending_open_id = req_id
        self.open_choice_title.setText(f'"{query}" was not found as a Windows app. Where should I open it?')
        while self.open_choice_btns.count():
            item = self.open_choice_btns.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

        for app_obj in local_options or []:
            btn = QPushButton(f"Open {app_obj.name} (Windows App)")
            btn.setObjectName("PrimaryBtn")
            btn.clicked.connect(lambda _=False, t=app_obj.target: self._answer_open_choice("local", t))
            self.open_choice_btns.addWidget(btn)

        row = QHBoxLayout()
        win_btn = QPushButton("Search Windows")
        win_btn.clicked.connect(lambda: self._answer_open_choice("search_windows", query))
        web_btn = QPushButton("Open on Web")
        if not local_options:
            web_btn.setObjectName("PrimaryBtn")
        web_btn.clicked.connect(lambda: self._answer_open_choice("web", web_url))
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(lambda: self._answer_open_choice("cancel", ""))
        row.addWidget(win_btn)
        row.addWidget(web_btn)
        row.addWidget(cancel_btn)
        row_host = QWidget()
        row_host.setLayout(row)
        self.open_choice_btns.addWidget(row_host)

        self.open_choice_card.setVisible(True)
        self._expand_from_pill()
        self.raise_()
        self.activateWindow()

    def _answer_open_choice(self, action: str, payload: str) -> None:
        req_id = self._pending_open_id
        self._pending_open_id = None
        self.open_choice_card.setVisible(False)
        self.adjustSize()
        if req_id:
            self.engine.answer_open_choice(req_id, action, payload)

    def _on_overlay_event(self, kind: str, x1: float, y1: float, x2: float, y2: float, label: str) -> None:
        if kind == "clear":
            self.overlay.clear_all()
        elif kind == "pulse":
            self.overlay.show_pulse(x1, y1, label=label)
        else:
            self.overlay.add_shape(OverlayShape(kind=kind, x1=x1, y1=y1, x2=x2, y2=y2, label=label))

    def _on_task_finished(self, ok: bool, summary: str) -> None:
        if self.confirm_card.isVisible():
            self.confirm_card.setVisible(False)
            self._pending_confirm_id = None
        if self.open_choice_card.isVisible():
            self.open_choice_card.setVisible(False)
            self._pending_open_id = None
        if ok:
            self._add_step_item(f"✓ {summary or 'Done'}", "#059669")
        else:
            self._add_step_item(f"✕ {summary}", "#DC2626")

        if self.pill.isVisible():
            if self._started_from_hidden:
                # Stay unobtrusive when invoked via hotkey from another app.
                self.pill.set_status("ready" if ok else "error", summary[:38] or ("Done" if ok else "Stopped"), False)
                self._pill_hide_timer.start(2200)
            else:
                QTimer.singleShot(300, self._expand_from_pill)

    def _auto_hide_pill(self) -> None:
        if not self._busy and not self.recorder.recording:
            self.pill.hide()

    def _on_stop(self) -> None:
        if self.recorder.recording:
            self.recorder.stop()
            self._set_mic_visual(False)
        self.engine.stop_current()

    def _on_escape_key(self) -> None:
        if self.confirm_card.isVisible():
            self._answer_confirm(False)
        elif self.open_choice_card.isVisible():
            self._answer_open_choice("cancel", "")
        elif self._busy:
            self._on_stop()

    def _clear_feed_for_new_run(self) -> None:
        self.answer_card.setVisible(False)
        self.answer_lbl.clear()
        self.steps_list.clear()
        self.steps_list.setVisible(True)
        self.footer_widget.setVisible(True)
        self.adjustSize()

    def _clear_feed(self) -> None:
        self.answer_card.setVisible(False)
        self.answer_lbl.clear()
        self.steps_list.clear()
        self.steps_list.setVisible(False)
        self.footer_widget.setVisible(self._busy)
        self.adjustSize()

    def _add_step_item(self, text: str, color: str) -> None:
        self.steps_list.setVisible(True)
        self.footer_widget.setVisible(True)
        item = QListWidgetItem(text)
        item.setForeground(QColor(color))
        self.steps_list.addItem(item)
        self.steps_list.scrollToBottom()
        self.adjustSize()

    def _collapse_to_pill(self) -> None:
        self._started_from_hidden = False
        self.hide()
        self.pill.show()

    def _hide_to_tray(self) -> None:
        self._started_from_hidden = True
        self.hide()
        self.pill.hide()

    def _expand_from_pill(self) -> None:
        self._pill_hide_timer.stop()
        self._started_from_hidden = False
        self.pill.hide()
        self.show()
        self.raise_()
        self.activateWindow()
        self.ask_box.setFocus()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self, self.engine)
        if dlg.exec():
            self.turbo_btn.setChecked(self.engine.settings.turbo)

    def _quit_app(self) -> None:
        self.hotkeys.stop()
        self.recorder.stop()
        self.overlay.clear_all()
        self.engine.shutdown()
        self.tray.hide()
        QApplication.quit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None


def run_app(start_in_tray: bool = False) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(_APP_QSS)
    app.setFont(QFont("Segoe UI", 10))
    win = SkydiveWindow(start_in_tray=start_in_tray)
    if not start_in_tray:
        win.show()
    return app.exec()
