"""Safe Windows application, folder, URL, and speech helpers for the desktop app."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..open_links import instant_link, link_error

# Friendly app names mapped to safe Windows executables or URI schemes.
_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "ms paint": "mspaint.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "windows terminal": "wt.exe",
    "terminal": "wt.exe",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "control panel": "control.exe",
    "snipping tool": "snippingtool.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "word": "winword.exe",
    "microsoft word": "winword.exe",
    "excel": "excel.exe",
    "microsoft excel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "outlook.exe",
    "vs code": "code",
    "vscode": "code",
    "visual studio code": "code",
    "spotify": "spotify.exe",
    "discord": "discord.exe",
    "vlc": "vlc.exe",
    "obs": "obs64.exe",
}

_WEB_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "linkedin": "https://www.linkedin.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com",
}

_FOLDER_ALIASES: dict[str, Path] = {
    "downloads": Path.home() / "Downloads",
    "download": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "document": Path.home() / "Documents",
    "desktop": Path.home() / "Desktop",
    "pictures": Path.home() / "Pictures",
    "photos": Path.home() / "Pictures",
    "music": Path.home() / "Music",
    "videos": Path.home() / "Videos",
    "home": Path.home(),
}


def _find_start_menu_shortcut(key: str) -> Path | None:
    roots = []
    appdata = os.environ.get("APPDATA")
    progdata = os.environ.get("ProgramData")
    if appdata:
        roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if progdata:
        roots.append(Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    exact: Path | None = None
    partial: Path | None = None
    for root in roots:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == key:
                exact = lnk
                break
            if key in stem and partial is None:
                partial = lnk
        if exact is not None:
            break
    return exact or partial


def _find_app_path_registry(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    candidates = [exe_name] if exe_name.lower().endswith(".exe") else [f"{exe_name}.exe", exe_name]
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for name in candidates:
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"
            try:
                with winreg.OpenKey(root, subkey) as k:
                    val, _ = winreg.QueryValueEx(k, None)
                    if isinstance(val, str):
                        path = val.strip().strip('"')
                        if path and Path(path).exists():
                            return path
            except OSError:
                continue
    return None


def open_target(raw_name: str) -> str:
    """Open an app, folder, or validated http/https/mailto URL on Windows.

    Returns the resolved target name for Brain tracking, or raises ValueError / OSError.
    """
    if sys.platform != "win32":
        raise RuntimeError("Windows open_target called on non-Windows platform")

    name = raw_name.strip()
    if not name:
        raise ValueError("open requires a target name")

    # 1. Validated URL or mailto draft (scheme or bare domain like example.com)
    maybe_url = instant_link(name)
    if maybe_url is not None:
        err = link_error(maybe_url)
        if err:
            raise ValueError(err)
        os.startfile(maybe_url)  # noqa: S606 - scheme validated by link_error
        return maybe_url

    key = name.lower().removesuffix(".exe").strip()
    raw_key = name.lower().strip()

    # 2. Common user folders (check OneDrive Desktop/Documents fallback too)
    if key in _FOLDER_ALIASES:
        folder = _FOLDER_ALIASES[key]
        if not folder.exists() and key in {"desktop", "documents", "pictures"}:
            od = Path.home() / "OneDrive" / folder.name
            if od.exists():
                folder = od
        if folder.exists():
            os.startfile(str(folder))  # noqa: S606
            return folder.name

    # 3. Direct safe URI schemes (ms-settings:) or alias executables
    target = _APP_ALIASES.get(raw_key) or _APP_ALIASES.get(key)
    if target:
        if target.endswith(":"):
            os.startfile(target)  # noqa: S606
            return name
        resolved = shutil.which(target) or _find_app_path_registry(target)
        if resolved:
            subprocess.Popen([resolved], close_fds=True)
            return name

    # 4. Executable on PATH or App Paths registry
    exe_hit = shutil.which(name) or shutil.which(f"{key}.exe") or _find_app_path_registry(key)
    if exe_hit:
        subprocess.Popen([exe_hit], close_fds=True)
        return name

    # 5. Start Menu shortcut (.lnk)
    lnk = _find_start_menu_shortcut(key)
    if lnk is not None:
        os.startfile(str(lnk))  # noqa: S606
        return lnk.stem

    # 6. Well-known web destinations ("Open YouTube", "Open Google", etc.)
    web_url = _WEB_ALIASES.get(raw_key) or _WEB_ALIASES.get(key)
    if web_url:
        os.startfile(web_url)  # noqa: S606
        return web_url

    raise ValueError(f"could not find Windows app, folder, or URL: {name!r}")


class WindowsSpeaker:
    """Non-blocking Windows SAPI speech synthesizer with instant cancel."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except OSError:
                pass
        self._proc = None

    def speak(self, text: str) -> None:
        self.stop()
        clean = " ".join(text.split())[:500]
        if not clean or sys.platform != "win32":
            return
        # Pass text via environment variable so PowerShell never evaluates arbitrary text.
        env = os.environ.copy()
        env["FREEFALL_TTS_TEXT"] = clean
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$s.Rate = 1; "
            "$s.Speak($env:FREEFALL_TTS_TEXT)"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", script],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError:
            self._proc = None
