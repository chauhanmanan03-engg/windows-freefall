"""Fast async execution & voice engine for the Windows Freefall desktop app."""

from __future__ import annotations

import array
import asyncio
import math
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .. import instant
from .._win32 import ensure_dpi_aware
from ..act.backend import make_input_backend
from ..act.executor import Executor
from ..act.interrupt import UserInputMonitor
from ..act.windows_open import WindowsSpeaker, open_target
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
from ..providers._http import aclose_all
from ..safety import KillSwitch, SafetyGate
from ..safety.gate import CLOSE_REASON, ESCAPED_REASON, SYSTEM_REASON, Verdict
from ..tasks import TaskStore
from ..telemetry import Telemetry
from .hotkeys import normalize_mic_pcm

_TIMESTAMP_ONLY = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?$")


@dataclass
class AppSettings:
    mode: str = "drive"  # drive | dry-run | guide
    speak_replies: bool = True
    smart_permissions: bool = True  # Only prompt on critical actions (delete/close/pay/credentials)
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


def _needs_user_popup(verdict: Verdict, smart_permissions: bool) -> bool:
    """Only ask the user for genuinely critical / irreversible actions."""
    reason = (verdict.reason or "").lower()
    if not smart_permissions:
        return verdict.risk >= 0.85 or reason.startswith("deletes:") or CLOSE_REASON.lower() in reason
    if reason.startswith("deletes:"):
        return True
    if CLOSE_REASON.lower() in reason or SYSTEM_REASON.lower() in reason:
        return True
    if "freefall agent" in reason or ESCAPED_REASON.lower() in reason:
        return True
    if verdict.risk >= 0.70:
        return True
    # Auto-grant ordinary unknowns ("the focused element is unknown", "multiline text presses Return", etc.)
    return False


class _GuiPrinter:
    """Routes Brain line events to clean UI signals while capturing answers and errors."""

    def __init__(self, engine: "FreefallEngine") -> None:
        self.engine = engine
        self.spoke = False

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
    """Owns a background asyncio event loop for voice, instant commands, and Brain runs."""

    status_changed = Signal(str, str)
    transcript_ready = Signal(str)
    step_added = Signal(str, str, str)
    answer_ready = Signal(str)
    confirm_requested = Signal(str, str, str)
    task_finished = Signal(bool, str)
    audio_level = Signal(float)
    config_updated = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        ensure_dpi_aware()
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

        self._handsfree_task: asyncio.Task | None = None
        self._handsfree_active = False

        # Warm capture objects reused across runs for low latency
        self._capture_display = None
        self._capture_backend = None
        self._last_scroll_dy = 0
        self._last_scroll_t = 0.0

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def load_current_config(self) -> Config:
        return load_config()

    def reload_status(self) -> None:
        try:
            cfg = self.load_current_config()
            self.config_updated.emit(cfg.provider, cfg.stt)
            if not _vendor_has_key(cfg, cfg.provider):
                self.status_changed.emit("warn", f"API key missing ({cfg.provider.partition(':')[0]})")
            else:
                self.status_changed.emit("ready", "Ready")
        except Exception as exc:
            self.status_changed.emit("error", f"Config error: {exc}")

    def prewarm(self) -> None:
        """Warm capture backend in background while user speaks."""
        self._loop.call_soon_threadsafe(self._ensure_capture_sync)

    def _ensure_capture_sync(self) -> None:
        if self._capture_display is None:
            try:
                cfg = self.load_current_config()
                self._capture_display = pick_display(cfg.display)
                self._capture_backend = make_backend("auto")
            except Exception:
                pass

    def submit_text(self, text: str, mode: str | None = None) -> None:
        clean = text.strip()
        if not clean:
            return
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_text, clean, use_mode)

    def submit_audio(self, pcm: bytes, rate: int, mode: str | None = None) -> None:
        if not pcm:
            self.status_changed.emit("ready", "Ready")
            return
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_audio, pcm, rate, use_mode)

    def start_quick_voice(self, mode: str | None = None) -> None:
        use_mode = mode or self.settings.mode
        self._loop.call_soon_threadsafe(self._schedule_quick_voice, use_mode)

    def stop_current(self) -> None:
        self.speaker.stop()
        self._loop.call_soon_threadsafe(self._cancel_active)

    def answer_confirmation(self, req_id: str, allow: bool) -> None:
        self._loop.call_soon_threadsafe(self._resolve_confirm, req_id, allow)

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
        if self._quick_voice_task is not None and not self._quick_voice_task.done():
            self._quick_voice_task.cancel()
        if self._active_task is not None and not self._active_task.done():
            self._active_task.cancel()

    def _resolve_confirm(self, req_id: str, allow: bool) -> None:
        if self._confirm_id == req_id and self._confirm_waiter is not None and not self._confirm_waiter.done():
            self._confirm_waiter.set_result(allow)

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
                self.status_changed.emit("ready", "Ready")

    async def _transcribe_then_execute(self, pcm: bytes, rate: int, mode: str) -> None:
        # Gate silence in 0 ms before making any STT request.
        if not heard_speech(pcm, rate):
            self.status_changed.emit("ready", "Ready")
            self.step_added.emit("info", "No speech detected — speak closer to the mic or hold Ctrl+Space longer.", "info")
            return

        self.status_changed.emit("thinking", "Understanding speech...")
        try:
            cfg = self.load_current_config()
            stt = make_stt(cfg.stt, cfg)
            raw = await stt.transcribe(pcm, rate)
            text = clean_transcript(raw)
        except Exception as exc:
            msg = f"Voice transcription failed: {exc}"
            self.status_changed.emit("error", "Voice error")
            self.step_added.emit("error", msg, "error")
            self.task_finished.emit(False, msg)
            return

        if not text or _TIMESTAMP_ONLY.fullmatch(text):
            self.status_changed.emit("ready", "Ready")
            self.step_added.emit("info", "Didn't catch clear words — please try again.", "info")
            return

        if is_stop(text):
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
        """One-shot VAD voice capture (Ctrl+Shift+Space): stops as soon as you finish speaking."""
        target_rate = 16000
        q: queue.Queue[bytes] = queue.Queue(maxsize=250)
        try:
            stream, actual_rate = self._open_mic_stream(q, target_rate)
        except Exception as exc:
            self.status_changed.emit("error", "Mic error")
            self.step_added.emit("error", str(exc), "error")
            return

        vad = EnergyVAD(sample_rate=target_rate, chunk_ms=30, hangover_ms=700)
        self.status_changed.emit("listening", "Listening — speak now...")
        self._ensure_capture_sync()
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
            self.status_changed.emit("ready", "Ready")

    async def _handsfree_loop(self) -> None:
        target_rate = 16000
        q: queue.Queue[bytes] = queue.Queue(maxsize=250)
        try:
            stream, actual_rate = self._open_mic_stream(q, target_rate)
        except Exception as exc:
            self.status_changed.emit("error", f"Mic error: {exc}")
            self._handsfree_active = False
            return

        vad = EnergyVAD(sample_rate=target_rate, chunk_ms=30, hangover_ms=700)
        self.status_changed.emit("listening", "Hands-free listening...")
        try:
            while self._handsfree_active:
                await asyncio.sleep(0.02)
                busy = (self._active_task is not None and not self._active_task.done()) or self.speaker._proc is not None and self.speaker._proc.poll() is None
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

    async def _try_instant_fast_path(self, text: str, mode: str, cfg: Config) -> bool:
        """Execute instant commands (open Notepad, scroll, click, shortcuts) in ~15 ms without LLM/capture."""
        if mode != "drive":
            return False
        self._ensure_capture_sync()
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

        # Instant `open` launches directly with zero screen capture or LLM wait.
        if intent.kind == "open":
            self.status_changed.emit("acting", f"Opening {intent.text}...")
            self.step_added.emit("step", f'open "{intent.text}"', "running")
            try:
                opened = await asyncio.to_thread(open_target, intent.text)
                msg = f"Opened {opened}"
                self.answer_ready.emit(msg)
                if self.settings.speak_replies:
                    self.speaker.speak(msg)
                self.status_changed.emit("ready", "Done")
                self.task_finished.emit(True, msg)
                return True
            except Exception as exc:
                # Fall back to LLM planner if local open lookup didn't recognize an unusual name.
                self.step_added.emit("info", f"Searching screen for {intent.text} ({exc})...", "info")
                return False

        # Instant scroll / click / shortcut / type via SendInput
        cx, cy = cursor_position()
        lines = instant.plan(intent, frame_w, frame_h, pointer=(int(cx), int(cy)))
        if not lines:
            return False

        self.status_changed.emit("acting", "Executing...")
        clock = SessionClock()
        killswitch = KillSwitch()
        self._killswitch = killswitch
        executor = Executor(make_input_backend(True), clock, killswitch, live=True, open_handler=open_target)
        decider = get_decider("local", cfg)
        gate = SafetyGate(
            decider,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            mode=cfg.risk_check,
            confirm=self._make_confirm_cb(killswitch, live=True),
            live=True,
            confirmations=True,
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
            if verdict.action == "confirm" and _needs_user_popup(verdict, self.settings.smart_permissions):
                ok = await gate.confirm(cmd, verdict)  # type: ignore[misc]
                if not ok:
                    self.status_changed.emit("ready", "Cancelled")
                    self.task_finished.emit(False, "Cancelled")
                    return True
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
            # Smart permissions: auto-allow routine desktop actions without interrupting the user.
            if not _needs_user_popup(verdict, self.settings.smart_permissions):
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

    async def _execute_task(self, text: str, mode: str) -> None:
        live = mode == "drive"
        guide = mode == "guide"
        cfg = self.load_current_config()

        try:
            if await self._try_instant_fast_path(text, mode, cfg):
                return
        except Exception:
            pass

        self.status_changed.emit("thinking", "Thinking...")
        self.speaker.stop()

        clock = SessionClock()
        tele = Telemetry(cfg.runs_dir, clock)
        tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)
        capturer: Capturer | None = None
        monitor: UserInputMonitor | None = None
        killswitch = KillSwitch()
        self._killswitch = killswitch

        try:
            provider = get_provider(cfg.provider, cfg)
            # Use local decider when configured (or fallback) for zero-latency step checks.
            decider_spec = cfg.decider if _vendor_has_key(cfg, cfg.decider) else "local"
            decider = get_decider(decider_spec, cfg)

            self._ensure_capture_sync()
            display = self._capture_display or pick_display(cfg.display)
            backend = self._capture_backend or make_backend("auto")
            exec_backend = make_input_backend(live)
            executor = Executor(exec_backend, clock, killswitch, live=live, open_handler=open_target if live else None)

            loop = asyncio.get_running_loop()

            def capture_lost() -> None:
                killswitch.trigger("screen capture failed")
                loop.call_soon_threadsafe(executor.release_all)

            ring = FrameRing(cfg.ring_size)
            capturer = Capturer(
                backend,
                display,
                clock,
                ring,
                fps=cfg.fps,
                max_edge=cfg.max_edge,
                jpeg_quality=cfg.jpeg_quality,
                gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
                on_capture_lost=capture_lost,
            )
            capturer.start()

            gate = SafetyGate(
                decider,
                threshold=cfg.risk_threshold,
                timeout_s=cfg.risk_timeout_s,
                mode=cfg.risk_check,
                confirm=self._make_confirm_cb(killswitch, live),
                live=live,
                confirmations=True,
                fast_path=cfg.risk_fast_path,
            )

            started_at = time.monotonic()
            gui_printer = _GuiPrinter(self)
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
                    max_turns=cfg.turns_for(mode),
                    max_seconds=cfg.max_seconds,
                    max_tokens=cfg.max_tokens,
                    frames_per_turn=cfg.frames_per_turn,
                    app_response_timeout_s=cfg.app_response_timeout_s,
                    coordinate_space=cfg.coordinate_space,
                    language=cfg.stt_language,
                    dry_run=not live,
                    guide=guide,
                    app_client=False,
                    show_events=False,
                ),
            )

            if live:
                executor.user_event_count = lambda: brain.takeovers

                def on_user_input(kind, keycode=None, at=None):
                    if self._confirming or (time.monotonic() - started_at) < 0.45:
                        return
                    loop.call_soon_threadsafe(brain.interrupt, f"user {kind}", keycode, time.monotonic() if at is None else at)

                monitor = UserInputMonitor(
                    killswitch,
                    on_user_input=on_user_input,
                    on_kill=lambda: loop.call_soon_threadsafe(self.step_added.emit, "stop", "Esc x2 pressed — stopped", "error"),
                ).start()
                brain.user_idle = monitor.idle_for
                if monitor.error:
                    self.step_added.emit("warn", f"Input hook warning: {monitor.error}", "error")

            self.status_changed.emit("acting" if live else "thinking", "Acting..." if live else "Thinking...")
            request = tasks.add(text, activate=True)
            brain.note_task_id = request.id
            result = await brain.run(text)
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
            if capturer is not None:
                capturer.stop()
            tele.close()
            tasks.close()
