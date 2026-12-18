"""Global Windows hotkeys (Ctrl+Space hold PTT, Ctrl+Shift+Space quick voice, Esc x2 stop) and mic capture."""

from __future__ import annotations

import array
import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

from ..audio.sources import resample

if sys.platform == "win32":
    WH_KEYBOARD_LL = 13
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_QUIT = 0x0012
    VK_SPACE = 0x20
    VK_ESCAPE = 0x1B
    VK_CONTROL = 0x11
    VK_LCONTROL = 0xA2
    VK_RCONTROL = 0xA3
    VK_LSHIFT = 0xA0
    VK_RSHIFT = 0xA1
    VK_LMENU = 0xA4
    VK_RMENU = 0xA5
    LLKHF_INJECTED = 0x10

    LRESULT = ctypes.c_ssize_t
    ULONG_PTR = ctypes.c_size_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]


class GlobalHotkeyMonitor:
    """Listen-only Windows keyboard hook:
    - Hold Ctrl+Space -> Push-to-Talk (release to run immediately)
    - Tap Ctrl+Shift+Space -> One-shot hands-free voice command (auto-stops on silence)
    - Esc x2 within 1 s -> Emergency stop
    """

    def __init__(
        self,
        on_ptt_down: Callable[[], None] | None = None,
        on_ptt_up: Callable[[], None] | None = None,
        on_quick_voice: Callable[[], None] | None = None,
        on_escape_twice: Callable[[], None] | None = None,
        ptt_enabled: bool = True,
    ) -> None:
        self.on_ptt_down = on_ptt_down
        self.on_ptt_up = on_ptt_up
        self.on_quick_voice = on_quick_voice
        self.on_escape_twice = on_escape_twice
        self.ptt_enabled = ptt_enabled
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._ptt_active = False
        self._quick_latch = False
        self._ctrl_down = False
        self._last_esc = 0.0
        self.error: str | None = None

    def start(self) -> GlobalHotkeyMonitor:
        if sys.platform != "win32" or self._thread is not None:
            return self
        self._ready.clear()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="freefall-ptt-hook", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return self

    def stop(self) -> None:
        self._stop.set()
        if sys.platform == "win32" and self._thread_id is not None:
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except OSError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._thread_id = None

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HANDLE

        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        def is_down(vk: int) -> bool:
            return bool(user32.GetAsyncKeyState(vk) & 0x8000)

        def kb_proc(n_code: int, wparam: int, lparam: int) -> int:
            if n_code >= 0:
                try:
                    info = KBDLLHOOKSTRUCT.from_address(int(lparam))
                    vk = int(info.vkCode)
                    injected = bool(info.flags & LLKHF_INJECTED)
                    if not injected:
                        down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                        up = wparam in (WM_KEYUP, WM_SYSKEYUP)
                        if vk in (VK_CONTROL, VK_LCONTROL, VK_RCONTROL):
                            self._ctrl_down = down
                            if up and self._ptt_active:
                                self._ptt_active = False
                                if self.on_ptt_up:
                                    self.on_ptt_up()
                        elif vk == VK_SPACE and self.ptt_enabled:
                            ctrl_held = self._ctrl_down or is_down(VK_LCONTROL) or is_down(VK_RCONTROL)
                            shift_held = is_down(VK_LSHIFT) or is_down(VK_RSHIFT)
                            alt_held = is_down(VK_LMENU) or is_down(VK_RMENU)
                            if down and ctrl_held and shift_held and not alt_held:
                                if not self._quick_latch:
                                    self._quick_latch = True
                                    if self.on_quick_voice:
                                        self.on_quick_voice()
                            elif up and self._quick_latch:
                                self._quick_latch = False
                            elif down and ctrl_held and not shift_held and not alt_held and not self._ptt_active:
                                self._ptt_active = True
                                if self.on_ptt_down:
                                    self.on_ptt_down()
                            elif up and self._ptt_active:
                                self._ptt_active = False
                                if self.on_ptt_up:
                                    self.on_ptt_up()
                        elif down and vk == VK_ESCAPE:
                            now = time.monotonic()
                            if now - self._last_esc <= 1.0:
                                self._last_esc = 0.0
                                if self.on_escape_twice:
                                    self.on_escape_twice()
                            else:
                                self._last_esc = now
                except Exception:
                    pass
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        proc_ref = HOOKPROC(kb_proc)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, proc_ref, kernel32.GetModuleHandleW(None), 0)
        if not hook:
            self.error = f"hotkey hook unavailable (Windows error {ctypes.get_last_error()})"
            self._ready.set()
            return

        self._thread_id = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
        finally:
            user32.UnhookWindowsHookEx(hook)


def normalize_mic_pcm(pcm: bytes) -> bytes:
    """Apply gentle automatic gain to quiet laptop microphone recordings without clipping."""
    if len(pcm) < 4:
        return pcm
    samples = array.array("h")
    samples.frombytes(pcm)
    peak = max((abs(s) for s in samples), default=0)
    if peak < 150 or peak >= 8000:
        return pcm
    gain = min(6.0, 16000.0 / peak)
    boosted = array.array("h", (max(-32767, min(32767, int(s * gain))) for s in samples))
    return boosted.tobytes()


class MicRecorder:
    """Thread-safe mono PCM16 microphone recorder with 48 kHz fallback and live RMS level."""

    def __init__(self, target_rate: int = 16000) -> None:
        self.target_rate = target_rate
        self._capture_rate = target_rate
        self.device: int | None = None
        self._stream = None
        self._chunks: list[bytes] = []
        self._lock = threading.Lock()
        self._recording = False
        self.on_level: Callable[[float], None] | None = None

    @property
    def recording(self) -> bool:
        return self._recording

    def start(self, device: int | None = None) -> None:
        if self._recording:
            return
        import sounddevice as sd

        if device is not None:
            self.device = device
        with self._lock:
            self._chunks.clear()

        def cb(indata, frames, t, status):
            raw = bytes(indata)
            with self._lock:
                self._chunks.append(raw)
            if self.on_level is not None and raw:
                samples = array.array("h")
                samples.frombytes(raw)
                if samples:
                    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
                    self.on_level(min(1.0, rms * 6.0))

        last_err: Exception | None = None
        for rate in (self.target_rate, 48000, 44100):
            try:
                stream = sd.RawInputStream(
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=int(rate * 0.03),
                    device=self.device,
                    callback=cb,
                )
                stream.start()
                self._stream = stream
                self._capture_rate = rate
                self._recording = True
                return
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Could not open microphone: {last_err}")

    def stop(self) -> tuple[bytes, int]:
        if not self._recording:
            return b"", self.target_rate
        self._recording = False
        stream = self._stream
        self._stream = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        with self._lock:
            pcm = b"".join(self._chunks)
            self._chunks.clear()
        if self.on_level is not None:
            self.on_level(0.0)
        if self._capture_rate != self.target_rate and pcm:
            pcm = resample(pcm, self._capture_rate, self.target_rate)
        return normalize_mic_pcm(pcm), self.target_rate


def list_input_devices() -> list[tuple[int | None, str]]:
    """Return [(device_index, display_name), ...] starting with System Default."""
    devices: list[tuple[int | None, str]] = [(None, "System Default Microphone")]
    try:
        import sounddevice as sd

        for idx, dev in enumerate(sd.query_devices()):
            if int(dev.get("max_input_channels", 0)) > 0:
                name = str(dev.get("name", f"Device {idx}"))
                if dev.get("hostapi") == 0:
                    devices.append((idx, name))
        if len(devices) == 1:
            for idx, dev in enumerate(sd.query_devices()):
                if int(dev.get("max_input_channels", 0)) > 0:
                    devices.append((idx, str(dev.get("name", f"Device {idx}"))))
    except Exception:
        pass
    return devices
