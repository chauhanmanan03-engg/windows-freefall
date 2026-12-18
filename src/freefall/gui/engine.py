"""Async execution & voice engine for the Windows Freefall desktop app."""

from __future__ import annotations

import asyncio
import os
import queue
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Signal

from .._win32 import ensure_dpi_aware
from ..act.backend import make_input_backend
from ..act.executor import Executor
from ..act.interrupt import UserInputMonitor
from ..act.windows_open import WindowsSpeaker, open_target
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
from ..commands import describe_command
from ..config import Config, load_config
from ..decide import get_decider
from ..providers import get_provider
from ..providers._http import aclose_all
from ..safety import KillSwitch, SafetyGate
from ..tasks import TaskStore
from ..telemetry import Telemetry


@dataclass
class AppSettings:
    mode: str = "drive"  # drive | dry-run | guide
    speak_replies: bool = True
    confirmations: bool = True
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


class _GuiPrinter:
    """Routes Brain line events to clean UI signals while capturing say/error/step details."""

    def __init__(self, engine: "FreefallEngine") -> None:
        self.engine = engine

    def __call__(self, msg: str) -> None:
        text = str(msg).strip()
        if not text:
            return
        if text.startswith("cmd "):
            # Format: "cmd 1.1  click 640 360"
            body = text.split("  ", 1)[-1].strip()
            if body.startswith("say ") or body.startswith("done "):
                return
            if body.startswith("answer "):
                ans = body[7:].strip().strip('"')
                if ans:
                    self.engine.answer_ready.emit(ans)
                    if self.engine.settings.speak_replies:
                        self.engine.speaker.speak(ans)
                return
            self.engine.step_added.emit("step", body, "running")
        elif text.startswith("say: "):
            spoken = text[5:].strip().strip('"')
            if spoken:
                self.engine.answer_ready.emit(spoken)
                if self.engine.settings.speak_replies:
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
    """Owns a background asyncio event loop for voice transcription and Brain runs."""

    status_changed = Signal(str, str)  # (state_key, human_label)
    transcript_ready = Signal(str)
    step_added = Signal(str, str, str)  # (kind, message, status)
    answer_ready = Signal(str)
    confirm_requested = Signal(str, str, str)  # (req_id, command_summary, reason)
    task_finished = Signal(bool, str)  # (ok, summary)
    audio_level = Signal(float)
    config_updated = Signal(str, str)  # (provider, stt)

    def __init__(self) -> None:
        super().__init__()
        ensure_dpi_aware()
        self.settings = AppSettings()
        self.speaker = WindowsSpeaker()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="freefall-engine", daemon=True)
        self._thread.start()

        self._active_task: asyncio.Task | None = None
        self._killswitch: KillSwitch | None = None
        self._confirming = False
        self._confirm_waiter: asyncio.Future[bool] | None = None
        self._confirm_id: str | None = None

        self._handsfree_task: asyncio.Task | None = None
        self._handsfree_active = False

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
                self.status_changed.emit("warn", f"Key missing for {cfg.provider.partition(':')[0]}")
            else:
                self.status_changed.emit("ready", "Ready")
        except Exception as exc:
            self.status_changed.emit("error", f"Config error: {exc}")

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

    def stop_current(self) -> None:
        self.speaker.stop()
        self._loop.call_soon_threadsafe(self._cancel_active)

    def answer_confirmation(self, req_id: str, allow: bool) -> None:
        self._loop.call_soon_threadsafe(self._resolve_confirm, req_id, allow)

    def set_handsfree(self, enabled: bool) -> None:
        self._loop.call_soon_threadsafe(self._toggle_handsfree, enabled)

    def shutdown(self) -> None:
        self.speaker.stop()

        def _stop_all() -> None:
            self._cancel_active()
            if self._handsfree_task and not self._handsfree_task.done():
                self._handsfree_task.cancel()
            self._loop.stop()

        if self._loop.is_running():
            self._loop.call_soon_threadsafe(_stop_all)
            self._thread.join(timeout=2.0)

    def _cancel_active(self) -> None:
        if self._killswitch is not None:
            self._killswitch.trigger("stopped by user")
        if self._confirm_waiter is not None and not self._confirm_waiter.done():
            self._confirm_waiter.set_result(False)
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
        self.status_changed.emit("thinking", "Transcribing voice...")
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
        finally:
            await aclose_all()

        if not heard_speech(text):
            self.status_changed.emit("ready", "Ready")
            self.step_added.emit("info", "Didn't catch any words — try holding Ctrl+Space a bit longer.", "info")
            return

        if is_stop(text):
            self.stop_current()
            self.status_changed.emit("ready", "Stopped")
            return

        self.transcript_ready.emit(text)
        await self._execute_task(text, mode)

    async def _handsfree_loop(self) -> None:
        import sounddevice as sd

        rate = 16000
        chunk_ms = 30
        blocksize = rate * chunk_ms // 1000
        vad = EnergyVAD(sample_rate=rate, chunk_ms=chunk_ms)
        q: queue.Queue[bytes] = queue.Queue(maxsize=200)

        def cb(indata, frames, t, status):
            try:
                q.put_nowait(bytes(indata))
            except queue.Full:
                pass

        try:
            stream = sd.RawInputStream(
                samplerate=rate,
                channels=1,
                dtype="int16",
                blocksize=blocksize,
                device=self.settings.mic_device,
                callback=cb,
            )
            stream.start()
        except Exception as exc:
            self.status_changed.emit("error", f"Mic error: {exc}")
            self._handsfree_active = False
            return

        self.status_changed.emit("listening", "Hands-free listening...")
        try:
            while self._handsfree_active:
                await asyncio.sleep(0.02)
                # Drain chunks while busy so stale audio isn't processed after execution
                busy = self._active_task is not None and not self._active_task.done()
                while not q.empty():
                    chunk = q.get_nowait()
                    if busy:
                        vad.reset()
                        continue
                    event = vad.feed(chunk)
                    if event is not None and event.kind == "end" and event.audio:
                        self.audio_level.emit(0.0)
                        await self._transcribe_then_execute(event.audio, rate, self.settings.mode)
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

    async def _execute_task(self, text: str, mode: str) -> None:
        live = mode == "drive"
        guide = mode == "guide"
        self.status_changed.emit("thinking", "Thinking...")
        self.speaker.stop()

        cfg = self.load_current_config()
        clock = SessionClock()
        tele = Telemetry(cfg.runs_dir, clock)
        tasks = TaskStore(Path(cfg.data_dir) / "tasks.sqlite", session=tele.session_id)
        capturer: Capturer | None = None
        monitor: UserInputMonitor | None = None
        killswitch = KillSwitch()
        self._killswitch = killswitch

        try:
            provider = get_provider(cfg.provider, cfg)
            decider_spec = cfg.decider if _vendor_has_key(cfg, cfg.decider) else "local"
            decider = get_decider(decider_spec, cfg)

            display = pick_display(cfg.display)
            backend = make_backend("auto")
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

            async def gui_confirm(cmd, verdict) -> bool:
                req_id = f"c-{int(time.monotonic() * 1000)}"
                desc = describe_command(cmd)
                reason = verdict.reason or "Needs your approval before acting"
                self._confirming = True
                self._confirm_id = req_id
                self._confirm_waiter = loop.create_future()
                self.status_changed.emit("paused", "Waiting for approval")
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
                        self.status_changed.emit("acting" if live else "thinking", "Acting..." if live else "Planning...")

            gate = SafetyGate(
                decider,
                threshold=cfg.risk_threshold,
                timeout_s=cfg.risk_timeout_s,
                mode=cfg.risk_check,
                confirm=gui_confirm,
                live=live,
                confirmations=self.settings.confirmations,
                fast_path=cfg.risk_fast_path,
            )

            started_at = time.monotonic()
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
                printer=_GuiPrinter(self),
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
                    # Ignore hand settle right after triggering & ignore clicks while answering our confirmation UI.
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

            self.status_changed.emit("acting" if live else "thinking", "Acting on Windows..." if live else "Thinking...")
            request = tasks.add(text, activate=True)
            brain.note_task_id = request.id
            result = await brain.run(text)
            if result.status == "done" and (rec := tasks.get(request.id)) and rec.status != "done":
                tasks.done(request.id)

            summary = result.summary or (result.error or result.status)
            ok = result.status in {"done", "asked", "max_turns"} or (not live and result.status == "unverified")
            if result.summary:
                self.answer_ready.emit(result.summary)
                if self.settings.speak_replies and not brain.said:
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
            await aclose_all()
            tele.close()
            tasks.close()
