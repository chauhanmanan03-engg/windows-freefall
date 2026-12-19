"""Fast Skydive-style async execution, voice, Turbo mode, and Windows app resolution engine."""

from __future__ import annotations

import array
import asyncio
import math
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from .. import instant
from .._win32 import ensure_dpi_aware
from ..act.backend import make_input_backend
from ..act.executor import ExecResult, Executor
from ..act.interrupt import UserInputMonitor
from ..act.windows_open import (
    InstalledApp,
    WindowsSpeaker,
    launch_installed_app,
    list_installed_apps,
    open_target,
    resolve_open_target,
    warm_app_catalog,
)
from ..audio.sources import resample
from ..audio.stt import make_stt
from ..audio.utterance import clean_transcript, heard_speech, is_stop
from ..audio.vad import EnergyVAD
from ..brain import Brain, BrainConfig
from ..capture.backends import make_backend
from ..capture.capturer import Capturer
from ..capture.displays import cursor_position, pick_display
from ..capture.gate import ChangeGate
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..commands import Command, describe_command, parse_line
from ..config import Config, load_config
from ..decide import get_decider
from ..providers import get_provider
from ..providers._http import aclose_all, client as http_client
from ..providers.gemini import GeminiProvider
from ..safety import KillSwitch, SafetyGate
from ..safety.gate import CLOSE_REASON, ESCAPED_REASON, SYSTEM_REASON, Verdict
from ..tasks import TaskStore
from ..telemetry import Telemetry
from ..types import Frame
from .hotkeys import normalize_mic_pcm

_TIMESTAMP_ONLY = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?$")
_HINDI_STOP = {"रुको", "बंद करो", "रोको", "स्टॉप", "stop", "ruko", "band karo"}
_WEB_REQUEST = re.compile(
    r"(?:वेब\s*पर\s*(?:खोलो|खोल\s*दो|खोलिए|सर्च\s*करो)|web\s*(?:par|pe)\s*(?:kholo|khol\s*do|open)|on\s+(?:the\s+)?web|in\s+browser|वेब\s*में)",
    re.I,
)
_ACTION_IN_OPEN = re.compile(
    r"(?:\s+(?:पर|पे|में|से|on|in|at|into|inside)\s+|^(?:play|search|watch|find|type|click|scroll|write)\s+|\b(?:सर्च|बजाओ|लिखो|देखो|ढूंढो)\b)",
    re.I,
)
_RUN_PLAY_SUFFIX = re.compile(r"\s+(?:चलाओ|चला\s*दो|ચલાવો|chalu\s*karo)[.!?।]*$", re.I)
_OPEN_LEAD_FILLER = re.compile(
    r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|मेरे\s+(?:कंप्यूटर|लैपटॉप|सिस्टम)\s+(?:में|पर)\s+|मेरे\s+पास\s+|my\s+(?:laptop|pc|computer|windows)\s+)",
    re.I,
)
_OPEN_SUFFIX = re.compile(
    r"^(.+?)\s+(?:खोलो|खोलिए|खोलें|खोल\s*दो|खोल\s*दें|खोल\s*दीजिए|चलाओ|चला\s*दो|ખોલો|ખોલ\s*દો|ચલાવો|kholo|khol\s*do|open\s*karo|chalu\s*karo|start\s*karo|launch\s*karo)[.!?।]*$",
    re.I,
)
_BARE_OPEN_CANDIDATE = re.compile(r"^[\w .'\-\u0900-\u097F\u0A80-\u0AFF]{2,45}$")
_NON_APP_BARE = {
    "hi",
    "hello",
    "hey",
    "click",
    "double click",
    "right click",
    "scroll up",
    "scroll down",
    "next tab",
    "previous tab",
    "zoom in",
    "zoom out",
    "undo",
    "reload",
    "refresh",
    "help",
    "test",
    "ok",
    "yes",
    "no",
    "cancel",
}


@dataclass
class AppSettings:
    mode: str = "drive"  # drive | dry-run | guide
    turbo: bool = True  # Zero unnecessary popups, minimal thinking, capped waits, fastest execution
    speak_replies: bool = True
    smart_permissions: bool = False  # Overridden off in Turbo mode; only critical safety prompts if Turbo is off
    ptt_hotkey: bool = True
    mic_device: int | None = None


def _vendor_has_key(cfg: Config, spec: str) -> bool:
    vendor = spec.partition(":")[0].lower()
    if vendor == "structured":
        vendor = spec.partition(":")[2].partition(":")[0].lower()
    if vendor in {"local", "fake", "ollama", "lmstudio", "vllm", "nemotron"}:
        return True
    if vendor == "jev":
        return cfg.api_key("typesafe") is not None
    return cfg.api_key(vendor) is not None


def _needs_user_popup(verdict: Verdict, *, turbo: bool, smart_permissions: bool) -> bool:
    """In Turbo mode, skip all confirmation popups (hard-deny & password rules still enforce silently)."""
    if turbo or not smart_permissions:
        return False
    reason = (verdict.reason or "").lower()
    if reason.startswith("deletes:") or CLOSE_REASON.lower() in reason or SYSTEM_REASON.lower() in reason:
        return True
    if "freefall agent" in reason or ESCAPED_REASON.lower() in reason:
        return True
    return verdict.risk >= 0.70


def _make_smart_provider(spec: str, cfg: Config, *, turbo: bool):
    """Build provider; use minimal thinking in Turbo mode for sub-second reactions, low/medium otherwise."""
    vendor, _, model = spec.partition(":")
    if vendor.lower() == "gemini" and model:
        clean = model.removeprefix("models/")
        if re.search(r"gemini-(?:3|4)", clean) and not any(t in clean for t in ("live", "image", "tts", "transcribe")):
            level = "minimal" if turbo else "low"
            if clean.startswith("gemini-4") or clean.startswith("gemini-3.8"):
                level = "low"
            return GeminiProvider(clean, cfg.api_key("gemini"), cfg.base_url("gemini"), thinking={"thinkingLevel": level})
    return get_provider(spec, cfg)


def extract_open_query(text: str) -> tuple[str, bool] | None:
    """Return (target_name, force_web) for English/Hindi/Gujarati open phrases or bare app names."""
    clean = text.strip().rstrip(".!?।")
    if not clean:
        return None

    force_web = bool(_WEB_REQUEST.search(clean))
    stripped = _WEB_REQUEST.sub(" ", clean).strip()
    stripped = _OPEN_LEAD_FILLER.sub("", stripped).strip()

    # Do not intercept multi-clause compound tasks or in-app actions ("YouTube पर Venom Stack चलाओ")
    if any(sep in stripped for sep in (",", " और ", " and ", " then ", " फिर ", " उसके बाद ", " ત્યાર બાદ ")):
        return None
    if _ACTION_IN_OPEN.search(stripped):
        return None

    if m := _OPEN_SUFFIX.match(stripped):
        q = m.group(1).strip().strip("\"'")
        q = _OPEN_LEAD_FILLER.sub("", q).strip()
        q = re.sub(r"^(?:open|launch|start)\s+", "", q, flags=re.I).strip()
        if q:
            if not force_web and _RUN_PLAY_SUFFIX.search(stripped):
                probe = resolve_open_target(q, allow_catalog_scan=True)
                if probe.status not in {"local", "folder"} and not probe.local_options:
                    return None
            return (q, force_web)

    intent = instant.match(stripped, platform="windows")
    if intent is not None and intent.kind == "open":
        return (intent.text, force_web)

    if force_web and stripped:
        q = re.sub(r"^(?:open|launch|start)\s+", "", stripped, flags=re.I).strip()
        if q:
            return (q, True)

    low = stripped.lower()
    if low not in _NON_APP_BARE and len(stripped.split()) <= 4 and _BARE_OPEN_CANDIDATE.fullmatch(stripped):
        res = resolve_open_target(stripped, allow_catalog_scan=True)
        if res.status in {"local", "url", "folder"} or res.local_options:
            return (stripped, False)
    return None


class _TurboExecutor(Executor):
    """Executor variant that caps excessive LLM wait sleeps in Turbo mode."""

    def __init__(self, *args, max_wait_ms: int = 350, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._max_wait_ms = max_wait_ms

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        if cmd.verb == "wait" and self._max_wait_ms > 0:
            ms = int(cmd.args.get("ms") or 0)
            if ms > self._max_wait_ms:
                cmd = Command(
                    verb="wait",
                    args={"ms": self._max_wait_ms},
                    raw=f"wait {self._max_wait_ms}",
                    index=cmd.index,
                    source=cmd.source,
                )
        return await super().execute(cmd, frame)


class _GuiPrinter:
    """Routes Brain line events to clean UI signals and Skydive visual overlay markers."""

    def __init__(self, engine: "FreefallEngine", frame_scale_fn) -> None:
        self.engine = engine
        self.frame_scale_fn = frame_scale_fn
        self.spoke = False

    def _emit_overlay_for_cmd(self, body: str) -> None:
        try:
            cmd = parse_line(body)
        except Exception:
            return
        sx, sy = self.frame_scale_fn()
        v, a = cmd.verb, cmd.args
        if v in {"click", "double"}:
            self.engine.overlay_event.emit("pulse", float(a["x"]) * sx, float(a["y"]) * sy, 0.0, 0.0, "")
        elif v == "point" and "x" in a and "y" in a:
            self.engine.overlay_event.emit("point", float(a["x"]) * sx, float(a["y"]) * sy, 0.0, 0.0, str(a.get("label") or ""))
        elif v == "circle":
            self.engine.overlay_event.emit("circle", float(a["x"]) * sx, float(a["y"]) * sy, float(a["r"]) * sx, 0.0, "")
        elif v == "highlight":
            self.engine.overlay_event.emit("highlight", float(a["x"]) * sx, float(a["y"]) * sy, float(a["w"]) * sx, float(a["h"]) * sy, "")
        elif v == "arrow":
            self.engine.overlay_event.emit("arrow", float(a["x1"]) * sx, float(a["y1"]) * sy, float(a["x2"]) * sx, float(a["y2"]) * sy, "")
        elif v == "clear":
            self.engine.overlay_event.emit("clear", 0.0, 0.0, 0.0, 0.0, "")

    def __call__(self, msg: str) -> None:
        text = str(msg).strip()
        if not text:
            return
        if text.startswith("cmd "):
            body = text.split("  ", 1)[-1].strip()
            if body.startswith("say ") or body.startswith("done "):
                return
            if body.startswith("answer "):
                ans = body[7:].strip().strip('"')
                if ans:
                    self.engine.answer_ready.emit(ans)
                    if self.engine.settings.speak_replies:
                        self.spoke = True
                        self.engine.speaker.speak(ans)
                return
            self._emit_overlay_for_cmd(body)
            self.engine.step_added.emit("step", body, "running")
        elif text.startswith("say: "):
            spoken = text[5:].strip().strip('"')
            if spoken:
                self.engine.answer_ready.emit(spoken)
                if self.engine.settings.speak_replies:
                    self.spoke = True
                    self.engine.speaker.speak(spoken)
        elif text.startswith("  gate: deny"):
            self.engine.step_added.emit("warn", text.strip(), "error")
        elif text.startswith("  would post: "):
            self.engine.step_added.emit("preview", text.strip()[len("would post: ") :], "ok")
        elif text.startswith("  error:") or text.startswith("error:"):
            self.engine.step_added.emit("error", text.strip(), "error")
        elif text.startswith("KILL SWITCH"):
            self.engine.step_added.emit("stop", "Stopped (Esc x2)", "error")


class FreefallEngine(QObject):
    """Owns background asyncio loop, continuous screen stream, voice STT, and Turbo Brain runs."""

    status_changed = Signal(str, str)
    transcript_ready = Signal(str)
    step_added = Signal(str, str, str)
    answer_ready = Signal(str)
    confirm_requested = Signal(str, str, str)
    open_choice_requested = Signal(str, str, object, str)
    overlay_event = Signal(str, float, float, float, float, str)
    task_finished = Signal(bool, str)
    audio_level = Signal(float)
    config_updated = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        ensure_dpi_aware()
        warm_app_catalog()
        self.settings = AppSettings()
        self.speaker = WindowsSpeaker()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="freefall-engine", daemon=True)
        self._thread.start()

        self._active_task: asyncio.Task | None = None
        self._quick_voice_task: asyncio.Task | None = None
        self._killswitch: KillSwitch | None = None
        self._confirming = False
        self._confirm_waiter: asyncio.Future[bool] | None = None
        self._confirm_id: str | None = None

        self._open_choice_waiter: asyncio.Future[tuple[str, str]] | None = None
        self._open_choice_id: str | None = None

        self._handsfree_task: asyncio.Task | None = None
        self._handsfree_active = False

        # Continuous Skydive-style screen stream (0 ms frame readiness)
        self._capture_display = None
        self._capture_backend = None
        self._stream_ring: FrameRing | None = None
        self._stream_capturer: Capturer | None = None
        self._stream_clock: SessionClock | None = None

        self._last_scroll_dy = 0
        self._last_scroll_t = 0.0

        # Pre-warm screen stream and Gemini TLS connection silently on startup
        self._loop.call_soon_threadsafe(self._startup_prewarm)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _startup_prewarm(self) -> None:
        self._ensure_stream_running()
        asyncio.create_task(self._warm_gemini_tls())

    async def _warm_gemini_tls(self) -> None:
        try:
            cfg = self.load_current_config()
            if cfg.api_key("gemini"):
                await http_client(cfg.base_url("gemini")).head(cfg.base_url("gemini"), timeout=3.0)
        except Exception:
            pass

    def _ensure_stream_running(self) -> None:
        if self._stream_capturer is not None:
            return
        try:
            cfg = self.load_current_config()
            disp = pick_display(cfg.display)
            backend = make_backend("auto")
            clock = SessionClock()
            ring = FrameRing(cfg.ring_size)
            capturer = Capturer(
                backend,
                disp,
                clock,
                ring,
                fps=2.0,
                max_edge=cfg.max_edge,
                jpeg_quality=cfg.jpeg_quality,
                gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
            )
            capturer.start()
            self._capture_display = disp
            self._capture_backend = backend
            self._stream_clock = clock
            self._stream_ring = ring
            self._stream_capturer = capturer
        except Exception:
            pass

    def load_current_config(self) -> Config:
        return load_config()

    def reload_status(self) -> None:
        try:
            cfg = self.load_current_config()
            self.config_updated.emit(cfg.provider, cfg.stt)
            if not _vendor_has_key(cfg, cfg.provider):
                self.status_changed.emit("warn", f"API key missing ({cfg.provider.partition(':')[0]})")
            else:
                self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")
        except Exception as exc:
            self.status_changed.emit("error", f"Config error: {exc}")

    def prewarm(self) -> None:
        self._loop.call_soon_threadsafe(self._ensure_stream_running)

    def submit_text(self, text: str, mode: str | None = None) -> None:
        clean = text.strip()
        if not clean:
            return
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_text, clean, use_mode)

    def submit_audio(self, pcm: bytes, rate: int, mode: str | None = None) -> None:
        if not pcm:
            self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")
            return
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_audio, pcm, rate, use_mode)

    def start_quick_voice(self, mode: str | None = None) -> None:
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_quick_voice, use_mode)

    def stop_current(self) -> None:
        self.speaker.stop()
        self.overlay_event.emit("clear", 0.0, 0.0, 0.0, 0.0, "")
        self._loop.call_soon_threadsafe(self._cancel_active)

    def answer_confirmation(self, req_id: str, allow: bool) -> None:
        self._loop.call_soon_threadsafe(self._resolve_confirm, req_id, allow)

    def answer_open_choice(self, req_id: str, action: str, payload: str = "") -> None:
        self._loop.call_soon_threadsafe(self._resolve_open_choice, req_id, action, payload)

    def set_handsfree(self, enabled: bool) -> None:
        self._loop.call_soon_threadsafe(self._toggle_handsfree, enabled)

    def shutdown(self) -> None:
        self.speaker.stop()

        async def _close_http() -> None:
            await aclose_all()

        def _stop_all() -> None:
            self._cancel_active()
            if self._handsfree_task and not self._handsfree_task.done():
                self._handsfree_task.cancel()
            if self._stream_capturer is not None:
                self._stream_capturer.stop()
                self._stream_capturer = None
            asyncio.create_task(_close_http())
            self._loop.call_later(0.05, self._loop.stop)

        if self._loop.is_running():
            self._loop.call_soon_threadsafe(_stop_all)
            self._thread.join(timeout=2.0)

    def _cancel_active(self) -> None:
        if self._killswitch is not None:
            self._killswitch.trigger("stopped by user")
        if self._confirm_waiter is not None and not self._confirm_waiter.done():
            self._confirm_waiter.set_result(False)
        if self._open_choice_waiter is not None and not self._open_choice_waiter.done():
            self._open_choice_waiter.set_result(("cancel", ""))
        if self._quick_voice_task is not None and not self._quick_voice_task.done():
            self._quick_voice_task.cancel()
        if self._active_task is not None and not self._active_task.done():
            self._active_task.cancel()

    def _resolve_confirm(self, req_id: str, allow: bool) -> None:
        if self._confirm_id == req_id and self._confirm_waiter is not None and not self._confirm_waiter.done():
            self._confirm_waiter.set_result(allow)

    def _resolve_open_choice(self, req_id: str, action: str, payload: str) -> None:
        if self._open_choice_id == req_id and self._open_choice_waiter is not None and not self._open_choice_waiter.done():
            self._open_choice_waiter.set_result((action, payload))

    def _schedule_text(self, text: str, mode: str) -> None:
        if self._active_task is not None and not self._active_task.done():
            self._cancel_active()
        self._active_task = self._loop.create_task(self._execute_task(text, mode))

    def _schedule_audio(self, pcm: bytes, rate: int, mode: str) -> None:
        if self._active_task is not None and not self._active_task.done():
            self._cancel_active()
        self._active_task = self._loop.create_task(self._transcribe_then_execute(pcm, rate, mode))

    def _schedule_quick_voice(self, mode: str) -> None:
        if self._quick_voice_task is not None and not self._quick_voice_task.done():
            self._quick_voice_task.cancel()
            return
        if self._active_task is not None and not self._active_task.done():
            self._cancel_active()
        self._quick_voice_task = self._loop.create_task(self._quick_voice_once(mode))

    def _toggle_handsfree(self, enabled: bool) -> None:
        self._handsfree_active = enabled
        if enabled:
            if self._handsfree_task is None or self._handsfree_task.done():
                self._handsfree_task = self._loop.create_task(self._handsfree_loop())
        else:
            if self._handsfree_task is not None and not self._handsfree_task.done():
                self._handsfree_task.cancel()
            self.audio_level.emit(0.0)
            if self._active_task is None or self._active_task.done():
                self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")

    async def _transcribe_then_execute(self, pcm: bytes, rate: int, mode: str) -> None:
        if not heard_speech(pcm, rate):
            self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")
            self.step_added.emit("info", "No speech detected — speak closer or hold Ctrl+Space.", "info")
            return

        self.status_changed.emit("thinking", "Listening...")
        cfg = self.load_current_config()
        text = ""
        try:
            stt = make_stt(cfg.stt, cfg)
            raw = await stt.transcribe(pcm, rate)
            text = clean_transcript(raw)
        except Exception as exc:
            if cfg.stt.startswith("gemini:") and cfg.stt != "gemini:gemini-3.1-flash-lite":
                try:
                    stt = make_stt("gemini:gemini-3.1-flash-lite", cfg)
                    text = clean_transcript(await stt.transcribe(pcm, rate))
                except Exception as exc2:
                    msg = f"Voice transcription failed: {exc2}"
                    self.status_changed.emit("error", "Voice error")
                    self.step_added.emit("error", msg, "error")
                    self.task_finished.emit(False, msg)
                    return
            else:
                msg = f"Voice transcription failed: {exc}"
                self.status_changed.emit("error", "Voice error")
                self.step_added.emit("error", msg, "error")
                self.task_finished.emit(False, msg)
                return

        if not text or _TIMESTAMP_ONLY.fullmatch(text):
            self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")
            self.step_added.emit("info", "Didn't catch clear words — please try again.", "info")
            return

        if is_stop(text) or text.strip().lower().rstrip(".!?।") in _HINDI_STOP:
            self.stop_current()
            self.status_changed.emit("ready", "Stopped")
            return

        self.transcript_ready.emit(text)
        await self._execute_task(text, mode)

    def _open_mic_stream(self, q: queue.Queue[bytes], target_rate: int = 16000):
        import sounddevice as sd

        def make_cb():
            def cb(indata, frames, t, status):
                raw = bytes(indata)
                try:
                    q.put_nowait(raw)
                except queue.Full:
                    pass
                samples = array.array("h")
                samples.frombytes(raw)
                if samples:
                    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
                    self.audio_level.emit(min(1.0, rms * 6.0))

            return cb

        last_err: Exception | None = None
        for rate in (target_rate, 48000, 44100):
            try:
                stream = sd.RawInputStream(
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=int(rate * 0.03),
                    device=self.settings.mic_device,
                    callback=make_cb(),
                )
                stream.start()
                return stream, rate
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Mic unavailable: {last_err}")

    async def _quick_voice_once(self, mode: str) -> None:
        target_rate = 16000
        q: queue.Queue[bytes] = queue.Queue(maxsize=250)
        try:
            stream, actual_rate = self._open_mic_stream(q, target_rate)
        except Exception as exc:
            self.status_changed.emit("error", "Mic error")
            self.step_added.emit("error", str(exc), "error")
            return

        vad = EnergyVAD(sample_rate=target_rate, chunk_ms=30, hangover_ms=380)
        self.status_changed.emit("listening", "Listening — speak now...")
        self._ensure_stream_running()
        start_t = time.monotonic()
        captured_pcm: bytes | None = None
        try:
            while time.monotonic() - start_t < 15.0:
                await asyncio.sleep(0.02)
                while not q.empty():
                    chunk = q.get_nowait()
                    if actual_rate != target_rate:
                        chunk = resample(chunk, actual_rate, target_rate)
                    ev = vad.feed(chunk)
                    if ev is not None and ev.kind == "end" and ev.audio:
                        captured_pcm = normalize_mic_pcm(ev.audio)
                        break
                if captured_pcm is not None:
                    break
        except asyncio.CancelledError:
            return
        finally:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            self.audio_level.emit(0.0)

        if captured_pcm:
            await self._transcribe_then_execute(captured_pcm, target_rate, mode)
        else:
            self.status_changed.emit("ready", "Turbo Ready" if self.settings.turbo else "Ready")

    async def _handsfree_loop(self) -> None:
        target_rate = 16000
        q: queue.Queue[bytes] = queue.Queue(maxsize=250)
        try:
            stream, actual_rate = self._open_mic_stream(q, target_rate)
        except Exception as exc:
            self.status_changed.emit("error", f"Mic error: {exc}")
            self._handsfree_active = False
            return

        vad = EnergyVAD(sample_rate=target_rate, chunk_ms=30, hangover_ms=380)
        self.status_changed.emit("listening", "Hands-free listening...")
        try:
            while self._handsfree_active:
                await asyncio.sleep(0.02)
                busy = (self._active_task is not None and not self._active_task.done()) or (
                    self.speaker._proc is not None and self.speaker._proc.poll() is None
                )
                while not q.empty():
                    chunk = q.get_nowait()
                    if busy:
                        vad.reset()
                        continue
                    if actual_rate != target_rate:
                        chunk = resample(chunk, actual_rate, target_rate)
                    event = vad.feed(chunk)
                    if event is not None and event.kind == "end" and event.audio:
                        self.audio_level.emit(0.0)
                        pcm = normalize_mic_pcm(event.audio)
                        await self._transcribe_then_execute(pcm, target_rate, self.settings.mode)
                        vad.reset()
                        if self._handsfree_active:
                            self.status_changed.emit("listening", "Hands-free listening...")
                        break
        except asyncio.CancelledError:
            pass
        finally:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
            self.audio_level.emit(0.0)

    async def _ask_user_open_choice(self, query: str, local_options: list[InstalledApp], web_url: str) -> tuple[str, str]:
        req_id = f"open-{int(time.monotonic() * 1000)}"
        loop = asyncio.get_running_loop()
        self._open_choice_id = req_id
        self._open_choice_waiter = loop.create_future()
        self.status_changed.emit("paused", f"Choose how to open {query}")
        self.open_choice_requested.emit(req_id, query, local_options, web_url)
        try:
            return await asyncio.wait_for(self._open_choice_waiter, timeout=45.0)
        except asyncio.TimeoutError:
            return ("cancel", "")
        finally:
            self._open_choice_id = None
            self._open_choice_waiter = None

    async def _handle_open_with_priority(self, target_name: str, mode: str, *, force_web: bool = False) -> bool:
        """Open Windows local apps first; open web only when asked or after user choice."""
        res = await asyncio.to_thread(resolve_open_target, target_name, force_web=force_web)

        if res.status == "local" and res.app is not None:
            self.status_changed.emit("acting", f"Opening {res.label}...")
            self.step_added.emit("step", f'open "{res.label}" (Windows app)', "running")
            if mode == "dry-run":
                msg = f"Dry-run: would open Windows app {res.label}"
            else:
                opened = await asyncio.to_thread(launch_installed_app, res.app)
                msg = f"Opened {opened}"
            self.answer_ready.emit(msg)
            if self.settings.speak_replies:
                self.speaker.speak(msg)
            self.status_changed.emit("ready", "Done")
            self.task_finished.emit(True, msg)
            return True

        if res.status in {"url", "folder"} and res.url:
            self.status_changed.emit("acting", f"Opening {res.label}...")
            self.step_added.emit("step", f'open "{res.label}"', "running")
            if mode == "dry-run":
                msg = f"Dry-run: would open {res.label}"
            else:
                await asyncio.to_thread(os.startfile, res.url)  # type: ignore[attr-defined]
                msg = f"Opened {res.label}"
            self.answer_ready.emit(msg)
            if self.settings.speak_replies:
                self.speaker.speak(msg)
            self.status_changed.emit("ready", "Done")
            self.task_finished.emit(True, msg)
            return True

        if res.status == "ask":
            if mode == "dry-run":
                msg = f"'{target_name}' was not found as an exact Windows app (would ask: Windows vs Web)."
                self.answer_ready.emit(msg)
                self.status_changed.emit("ready", "Done")
                self.task_finished.emit(True, msg)
                return True

            action, payload = await self._ask_user_open_choice(target_name, res.local_options, res.web_url or "")
            if action == "local" and payload:
                chosen = next((a for a in res.local_options if a.target == payload), None)
                if chosen is not None:
                    opened = await asyncio.to_thread(launch_installed_app, chosen)
                    msg = f"Opened {opened}"
                    self.answer_ready.emit(msg)
                    self.status_changed.emit("ready", "Done")
                    self.task_finished.emit(True, msg)
                    return True
            elif action == "web" and (payload or res.web_url):
                url = payload or res.web_url or ""
                await asyncio.to_thread(os.startfile, url)  # type: ignore[attr-defined]
                msg = f"Opened on web: {url}"
                self.answer_ready.emit(msg)
                self.status_changed.emit("ready", "Done")
                self.task_finished.emit(True, msg)
                return True
            elif action == "search_windows":
                await asyncio.to_thread(
                    subprocess.Popen,
                    ["explorer.exe", f"search-ms:query={target_name}"],
                    close_fds=True,
                )
                msg = f"Searched Windows for {target_name}"
                self.answer_ready.emit(msg)
                self.status_changed.emit("ready", "Done")
                self.task_finished.emit(True, msg)
                return True

            self.status_changed.emit("ready", "Cancelled")
            self.task_finished.emit(False, "Cancelled")
            return True

        return False

    async def _try_instant_fast_path(self, text: str, mode: str, cfg: Config) -> bool:
        open_hit = extract_open_query(text)
        if open_hit is not None and mode in {"drive", "dry-run"}:
            target_q, force_web = open_hit
            return await self._handle_open_with_priority(target_q, mode, force_web=force_web)

        if mode != "drive":
            return False
        self._ensure_stream_running()
        disp = self._capture_display
        frame_w = int(disp.width_pt) if disp is not None else 1920
        frame_h = int(disp.height_pt) if disp is not None else 1080
        now = time.monotonic()
        last_scroll = (self._last_scroll_t, 0, self._last_scroll_dy) if self._last_scroll_dy else None
        intent = instant.match(
            text,
            last_scroll=last_scroll,
            now=now,
            platform="windows",
        )
        if intent is None:
            return False

        cx, cy = cursor_position()
        lines = instant.plan(intent, frame_w, frame_h, pointer=(int(cx), int(cy)))
        if not lines:
            return False

        self.status_changed.emit("acting", "Executing...")
        clock = SessionClock()
        killswitch = KillSwitch()
        self._killswitch = killswitch
        executor = _TurboExecutor(
            make_input_backend(True),
            clock,
            killswitch,
            live=True,
            open_handler=open_target,
            max_wait_ms=350 if self.settings.turbo else 0,
        )
        decider = get_decider("local", cfg)
        gate = SafetyGate(
            decider,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,
            confirm=self._make_confirm_cb(killswitch, live=True),
            live=True,
            confirmations=not self.settings.turbo,
            fast_path=cfg.risk_fast_path,
        )
        for raw_line in lines:
            cmd = parse_line(raw_line)
            verdict = await gate.assess(cmd, frame=None)
            if verdict.action == "deny":
                self.step_added.emit("error", f"Blocked: {verdict.reason}", "error")
                self.status_changed.emit("error", "Blocked")
                self.task_finished.emit(False, verdict.reason or "Blocked")
                return True
            if verdict.action == "confirm" and _needs_user_popup(
                verdict, turbo=self.settings.turbo, smart_permissions=self.settings.smart_permissions
            ):
                ok = await gate.confirm(cmd, verdict)  # type: ignore[misc]
                if not ok:
                    self.status_changed.emit("ready", "Cancelled")
                    self.task_finished.emit(False, "Cancelled")
                    return True
            if cmd.verb in {"click", "double"}:
                self.overlay_event.emit("pulse", float(cmd.args["x"]), float(cmd.args["y"]), 0.0, 0.0, "")
            self.step_added.emit("step", raw_line, "running")
            res = await executor.execute(cmd, None)
            if res.error:
                self.step_added.emit("error", res.error, "error")
                self.status_changed.emit("error", "Failed")
                self.task_finished.emit(False, res.error)
                return True
            if intent.kind == "scroll":
                self._last_scroll_dy = intent.dy
                self._last_scroll_t = time.monotonic()

        self.status_changed.emit("ready", "Done")
        self.task_finished.emit(True, "Done")
        return True

    def _make_confirm_cb(self, killswitch: KillSwitch, live: bool):
        loop = asyncio.get_running_loop()

        async def gui_confirm(cmd: Command, verdict: Verdict) -> bool:
            if not _needs_user_popup(
                verdict, turbo=self.settings.turbo, smart_permissions=self.settings.smart_permissions
            ):
                return True
            req_id = f"c-{int(time.monotonic() * 1000)}"
            desc = describe_command(cmd)
            reason = verdict.reason or "Needs your approval before acting"
            self._confirming = True
            self._confirm_id = req_id
            self._confirm_waiter = loop.create_future()
            self.status_changed.emit("paused", "Approval needed")
            self.confirm_requested.emit(req_id, desc, reason)
            try:
                return await asyncio.wait_for(self._confirm_waiter, timeout=30.0)
            except asyncio.TimeoutError:
                return False
            finally:
                self._confirming = False
                self._confirm_id = None
                self._confirm_waiter = None
                if not killswitch.stopped:
                    self.status_changed.emit("acting" if live else "thinking", "Acting..." if live else "Thinking...")

        return gui_confirm

    def _build_windows_hints(self, text: str) -> list[str]:
        apps = list_installed_apps(80)
        app_list = ", ".join(apps) if apps else "Notepad, Google Chrome, Visual Studio Code, Antigravity, YouTube Music"
        web_ok = bool(_WEB_REQUEST.search(text)) or "youtube" in text.lower() or "यूट्यूब" in text.lower()
        web_rule = (
            "The user explicitly requested a web resource; you may use Chrome/browser if needed."
            if web_ok
            else "Do NOT search the web or open a browser for any app installed locally. Only search the web if the user says 'web' or 'वेब पर खोलो'."
        )
        return [
            f"WINDOWS INSTALLED APPS ON THIS PC: {app_list}",
            "To open or switch to any installed Windows app immediately, emit: open \"<Exact App Name>\" (for example: open \"Visual Studio Code\", open \"Antigravity\", open \"YouTube Music\", open \"Google Chrome\"). NEVER press win or type into Windows Search for an installed app.",
            web_rule,
            "TURBO EXECUTION: Batch related clicks, typing, and press return in a single turn. NEVER emit wait > 350 ms. When YouTube is visible and user names a video (e.g. 'Venom Stack'), click the search input, type the query, and press return in one turn; then click the video thumbnail immediately on the next turn.",
        ]

    async def _execute_task(self, text: str, mode: str) -> None:
        live = mode == "drive"
        guide = mode == "guide"
        cfg = self.load_current_config()

        if await self._try_instant_fast_path(text, mode, cfg):
            return

        self.status_changed.emit("thinking", "Thinking...")
        self.speaker.stop()

        self._ensure_stream_running()
        ring = self._stream_ring
        display = self._capture_display or pick_display(cfg.display)
        clock = self._stream_clock or SessionClock()
        temp_capturer: Capturer | None = None
        if ring is None:
            backend = self._capture_backend or make_backend("auto")
            ring = FrameRing(cfg.ring_size)
            temp_capturer = Capturer(
                backend,
                display,
                clock,
                ring,
                fps=cfg.fps,
                max_edge=cfg.max_edge,
                jpeg_quality=cfg.jpeg_quality,
                gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
            )
            temp_capturer.start()

        tele = Telemetry(cfg.runs_dir, clock)
        # Isolated per-run TaskStore so stale old queued tasks never confuse Gemini.
        tasks = TaskStore(":memory:", session=tele.session_id)
        monitor: UserInputMonitor | None = None
        killswitch = KillSwitch()
        self._killswitch = killswitch

        try:
            provider = _make_smart_provider(cfg.provider, cfg, turbo=self.settings.turbo)
            decider_spec = "local" if self.settings.turbo else (cfg.decider if _vendor_has_key(cfg, cfg.decider) else "local")
            decider = get_decider(decider_spec, cfg)
            exec_backend = make_input_backend(live)

            user_explicit_web = bool(_WEB_REQUEST.search(text))

            def smart_open_sync(target_name: str) -> str:
                r = resolve_open_target(target_name, force_web=user_explicit_web and not resolve_open_target(target_name).app)
                if r.status == "local" and r.app is not None:
                    return launch_installed_app(r.app)
                if r.status in {"url", "folder"} and r.url:
                    os.startfile(r.url)  # type: ignore[attr-defined]
                    return r.label
                if user_explicit_web and r.web_url:
                    os.startfile(r.web_url)  # type: ignore[attr-defined]
                    return r.web_url
                fut = asyncio.run_coroutine_threadsafe(
                    self._ask_user_open_choice(target_name, r.local_options, r.web_url or ""),
                    self._loop,
                )
                act, payload = fut.result(timeout=46.0)
                if act == "local" and payload:
                    chosen = next((a for a in r.local_options if a.target == payload), None)
                    if chosen is not None:
                        return launch_installed_app(chosen)
                if act == "web" and (payload or r.web_url):
                    url = payload or r.web_url or ""
                    os.startfile(url)  # type: ignore[attr-defined]
                    return url
                if act == "search_windows":
                    subprocess.Popen(["explorer.exe", f"search-ms:query={target_name}"], close_fds=True)
                    return target_name
                raise ValueError(f"Cancelled opening {target_name!r}")

            executor = _TurboExecutor(
                exec_backend,
                clock,
                killswitch,
                live=live,
                open_handler=smart_open_sync if live else None,
                max_wait_ms=350 if self.settings.turbo else 0,
            )

            def frame_scale() -> tuple[float, float]:
                latest = ring.newest()
                if latest and latest.width > 0 and latest.height > 0:
                    return display.width_pt / latest.width, display.height_pt / latest.height
                return 1.0, 1.0

            gate = SafetyGate(
                decider,
                threshold=cfg.risk_threshold,
                timeout_s=cfg.risk_timeout_s,
                mode=cfg.risk_check,
                confirm=self._make_confirm_cb(killswitch, live),
                live=live,
                confirmations=not self.settings.turbo,
                fast_path=cfg.risk_fast_path,
            )

            started_at = time.monotonic()
            gui_printer = _GuiPrinter(self, frame_scale)
            brain = Brain(
                provider=provider,
                decider=decider,
                ring=ring,
                executor=executor,
                gate=gate,
                clock=clock,
                telemetry=tele,
                tasks=tasks,
                killswitch=killswitch,
                printer=gui_printer,
                cursor=cursor_position,
                config=BrainConfig(
                    max_turns=max(cfg.turns_for(mode), 16) if self.settings.turbo else cfg.turns_for(mode),
                    max_seconds=cfg.max_seconds,
                    max_tokens=cfg.max_tokens,
                    frames_per_turn=cfg.frames_per_turn,
                    app_response_timeout_s=0.55 if self.settings.turbo else cfg.app_response_timeout_s,
                    coordinate_space=cfg.coordinate_space,
                    language=cfg.stt_language,
                    dry_run=not live,
                    guide=guide,
                    draw=True,
                    app_client=False,
                    show_events=False,
                ),
            )
            hints = self._build_windows_hints(text)
            brain.hints.extend(hints)
            brain.private_hints.extend(hints)

            if live:
                executor.user_event_count = lambda: brain.takeovers

                def on_user_input(kind, keycode=None, at=None):
                    # Never abort on touchpad mouse_move drift; stop only on Esc x2 or deliberate click/key after 1s settle.
                    if kind == "mouse_move":
                        return
                    if self._confirming or (time.monotonic() - started_at) < 1.0:
                        return
                    loop.call_soon_threadsafe(brain.interrupt, f"user {kind}", keycode, time.monotonic() if at is None else at)

                loop = asyncio.get_running_loop()
                monitor = UserInputMonitor(
                    killswitch,
                    on_user_input=on_user_input,
                    on_kill=lambda: loop.call_soon_threadsafe(self.step_added.emit, "stop", "Esc x2 pressed — stopped", "error"),
                ).start()
                brain.user_idle = monitor.idle_for
                if monitor.error:
                    self.step_added.emit("warn", f"Input hook warning: {monitor.error}", "error")

            self.status_changed.emit("acting" if live else "thinking", "Turbo Acting..." if (live and self.settings.turbo) else ("Acting..." if live else "Thinking..."))
            request = tasks.add(text, activate=True)
            brain.note_task_id = request.id
            result = await brain.run(text)

            # Resilient fallback chain across best working Gemini models
            if (
                result.status == "error"
                and result.error
                and ("HTTP 503" in result.error or "HTTP 429" in result.error or "HTTP 404" in result.error)
                and cfg.provider.startswith("gemini:")
            ):
                for fb in ("gemini:gemini-3.5-flash-lite", "gemini:gemini-3.1-flash-lite"):
                    if fb == cfg.provider:
                        continue
                    self.step_added.emit("info", f"Switching to {fb.split(':', 1)[1]}...", "info")
                    brain.provider = _make_smart_provider(fb, cfg, turbo=self.settings.turbo)
                    result = await brain.run(text)
                    if result.status != "error":
                        break

            if result.status == "done" and (rec := tasks.get(request.id)) and rec.status != "done":
                tasks.done(request.id)

            summary = result.summary or (result.error or result.status)
            ok = result.status in {"done", "asked", "max_turns"} or (not live and result.status == "unverified")
            if result.summary:
                self.answer_ready.emit(result.summary)
                if self.settings.speak_replies and not brain.said and not gui_printer.spoke:
                    self.speaker.speak(result.summary)
            elif result.error:
                self.step_added.emit("error", result.error, "error")

            self.status_changed.emit("ready" if ok else "error", "Done" if ok else "Stopped")
            self.task_finished.emit(ok, summary)
        except asyncio.CancelledError:
            self.status_changed.emit("ready", "Stopped")
            self.task_finished.emit(False, "Cancelled")
        except Exception as exc:
            msg = str(exc)
            self.status_changed.emit("error", "Failed")
            self.step_added.emit("error", msg, "error")
            self.task_finished.emit(False, msg)
        finally:
            self._killswitch = None
            self._confirming = False
            if monitor is not None:
                monitor.stop()
            if temp_capturer is not None:
                temp_capturer.stop()
            tele.close()
            tasks.close()
