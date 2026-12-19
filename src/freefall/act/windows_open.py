"""Safe Windows application, folder, URL, StartApps/PWA discovery, and speech helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote_plus

from ..open_links import instant_link, link_error

_NON_ALNUM = re.compile(r"[^a-z0-9]+")

# Friendly app names mapped to safe Windows executables or URI schemes.
_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "fileexplorer": "explorer.exe",
    "explorer": "explorer.exe",
    "taskmanager": "taskmgr.exe",
    "commandprompt": "cmd.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "windowsterminal": "wt.exe",
    "terminal": "wt.exe",
    "settings": "ms-settings:",
    "windowssettings": "ms-settings:",
    "controlpanel": "control.exe",
    "snippingtool": "snippingtool.exe",
    "edge": "msedge.exe",
    "microsoftedge": "msedge.exe",
    "chrome": "chrome.exe",
    "googlechrome": "chrome.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "word": "winword.exe",
    "microsoftword": "winword.exe",
    "excel": "excel.exe",
    "microsoftexcel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "outlook.exe",
    "vscode": "code",
    "visualstudiocode": "code",
    "obs": "obs64.exe",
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

_WEB_ALIASES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "youtubemusic": "https://music.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "linkedin": "https://www.linkedin.com",
    "maps": "https://maps.google.com",
    "googlemaps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "googledrive": "https://drive.google.com",
    "spotify": "https://open.spotify.com",
    "netflix": "https://www.netflix.com",
    "reddit": "https://www.reddit.com",
}


def norm_app_name(name: str) -> str:
    """Normalize an app name by stripping spaces, hyphens, dots, and .exe/.lnk suffixes."""
    s = name.strip().lower()
    for suffix in (".exe", ".lnk", ".app"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
    return _NON_ALNUM.sub("", s)


@dataclass
class InstalledApp:
    name: str
    norm: str
    kind: str  # exe | lnk | appid | uri
    target: str


@dataclass
class OpenResolution:
    status: str  # local | url | folder | ask
    label: str
    app: InstalledApp | None = None
    url: str | None = None
    local_options: list[InstalledApp] = field(default_factory=list)
    web_url: str | None = None


class _AppCatalog:
    """In-memory index of installed Windows apps (StartApps, Start Menu, Local Programs, aliases)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._apps: list[InstalledApp] = []
        self._loaded = False

    def ensure_loaded(self, include_start_apps: bool = True) -> list[InstalledApp]:
        with self._lock:
            if self._loaded:
                return list(self._apps)
        apps = self._scan(include_start_apps=include_start_apps)
        with self._lock:
            self._apps = apps
            self._loaded = True
            return list(self._apps)

    def refresh_async(self) -> None:
        threading.Thread(target=lambda: self.ensure_loaded(include_start_apps=True), daemon=True).start()

    def _scan(self, include_start_apps: bool = True) -> list[InstalledApp]:
        items: list[InstalledApp] = []
        seen: set[tuple[str, str]] = set()

        def add(name: str, kind: str, target: str) -> None:
            n = norm_app_name(name)
            if not n:
                return
            key = (n, kind + ":" + target.lower())
            if key in seen:
                return
            seen.add(key)
            items.append(InstalledApp(name=name.strip(), norm=n, kind=kind, target=target))

        # 1. Start Menu & Desktop .lnk shortcuts
        roots: list[Path] = []
        for env_var, sub in [
            ("APPDATA", r"Microsoft\Windows\Start Menu\Programs"),
            ("ProgramData", r"Microsoft\Windows\Start Menu\Programs"),
        ]:
            base = os.environ.get(env_var)
            if base:
                roots.append(Path(base) / sub)
        roots.extend([Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"])
        for root in roots:
            if not root.is_dir():
                continue
            try:
                for lnk in root.rglob("*.lnk"):
                    if "uninstall" in lnk.stem.lower():
                        continue
                    add(lnk.stem, "lnk", str(lnk))
            except OSError:
                continue

        # 2. Local Programs (%LOCALAPPDATA%\Programs\<App>\<App>.exe)
        local_prog = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs"
        if local_prog.is_dir():
            try:
                for sub in local_prog.iterdir():
                    if not sub.is_dir():
                        continue
                    folder_norm = norm_app_name(sub.name)
                    for exe in sub.glob("*.exe"):
                        stem_low = exe.stem.lower()
                        if stem_low.startswith("unins") or "uninstall" in stem_low or "update" in stem_low:
                            continue
                        # Prefer executable matching folder name, or keep name cleanly
                        add(sub.name if norm_app_name(exe.stem) == folder_norm else exe.stem, "exe", str(exe))
            except OSError:
                pass

        # 3. Windows Store / UWP / Edge & Chrome PWAs (shell:AppsFolder via Get-StartApps)
        if include_start_apps and sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-WindowStyle",
                        "Hidden",
                        "-Command",
                        "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    creationflags=creationflags,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    if isinstance(data, dict):
                        data = [data]
                    for row in data:
                        nm = str(row.get("Name") or "").strip()
                        aid = str(row.get("AppID") or "").strip()
                        if nm and aid and "uninstall" not in nm.lower():
                            add(nm, "appid", aid)
            except Exception:
                pass

        return items


_CATALOG = _AppCatalog()


def warm_app_catalog() -> None:
    """Kick off background discovery of Windows apps so voice launches run in <10 ms."""
    if sys.platform == "win32":
        _CATALOG.refresh_async()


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


def launch_installed_app(app: InstalledApp) -> str:
    """Launch a resolved InstalledApp on Windows."""
    if sys.platform != "win32":
        raise RuntimeError("Windows launch_installed_app called on non-Windows platform")
    if app.kind == "uri":
        os.startfile(app.target)  # noqa: S606
    elif app.kind == "lnk":
        os.startfile(app.target)  # noqa: S606
    elif app.kind == "exe":
        subprocess.Popen([app.target], close_fds=True)
    elif app.kind == "appid":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.target}"], close_fds=True)
    else:
        raise ValueError(f"Unknown app kind {app.kind!r}")
    return app.name


def resolve_open_target(raw_name: str, *, allow_catalog_scan: bool = True) -> OpenResolution:
    """Resolve `raw_name` preferring Windows local apps first; ask when absent or ambiguous."""
    name = raw_name.strip()
    if not name:
        raise ValueError("open requires a target name")

    # 1. Explicit URL or bare domain (e.g. https://..., youtube.com, mailto:...)
    maybe_url = instant_link(name)
    if maybe_url is not None:
        err = link_error(maybe_url)
        if err:
            raise ValueError(err)
        return OpenResolution(status="url", label=maybe_url, url=maybe_url)

    norm = norm_app_name(name)
    if not norm:
        raise ValueError(f"invalid target name: {name!r}")

    # 2. Known Windows user folders
    if norm in _FOLDER_ALIASES:
        folder = _FOLDER_ALIASES[norm]
        if not folder.exists() and norm in {"desktop", "documents", "pictures"}:
            od = Path.home() / "OneDrive" / folder.name
            if od.exists():
                folder = od
        if folder.exists():
            return OpenResolution(status="folder", label=folder.name, url=str(folder))

    # 3. Direct built-in Windows aliases (Notepad, Calculator, Settings, Chrome, etc.)
    alias_target = _APP_ALIASES.get(norm)
    if alias_target:
        if alias_target.endswith(":"):
            return OpenResolution(
                status="local",
                label=name,
                app=InstalledApp(name=name, norm=norm, kind="uri", target=alias_target),
            )
        resolved = shutil.which(alias_target) or _find_app_path_registry(alias_target)
        if resolved:
            return OpenResolution(
                status="local",
                label=name,
                app=InstalledApp(name=name, norm=norm, kind="exe", target=resolved),
            )

    # 4. Full Windows installed apps catalog (StartApps PWAs/UWP, Start Menu .lnk, Local Programs)
    if sys.platform == "win32" and allow_catalog_scan:
        apps = _CATALOG.ensure_loaded(include_start_apps=True)
        # Prefer exe/lnk over appid when multiple exist for exact normalized name (e.g. Antigravity)
        priority = {"exe": 0, "lnk": 1, "appid": 2, "uri": 3}
        exact_matches = [a for a in apps if a.norm == norm]
        if exact_matches:
            exact_matches.sort(key=lambda a: priority.get(a.kind, 9))
            best = exact_matches[0]
            return OpenResolution(status="local", label=best.name, app=best)

    # 5. Direct executable on PATH or App Paths registry
    exe_hit = shutil.which(name) or shutil.which(f"{name.lower().removesuffix('.exe')}.exe") or _find_app_path_registry(name)
    if exe_hit:
        return OpenResolution(
            status="local",
            label=name,
            app=InstalledApp(name=name, norm=norm, kind="exe", target=exe_hit),
        )

    # 6. Not found as an exact Windows app -> find close local suggestions + web option, and ASK!
    local_suggestions: list[InstalledApp] = []
    if sys.platform == "win32" and allow_catalog_scan:
        seen_names: set[str] = set()
        for a in _CATALOG.ensure_loaded(include_start_apps=True):
            if norm in a.norm or a.norm in norm:
                if a.name.lower() not in seen_names:
                    seen_names.add(a.name.lower())
                    local_suggestions.append(a)
                if len(local_suggestions) >= 3:
                    break

    web_url = _WEB_ALIASES.get(norm) or f"https://www.google.com/search?q={quote_plus(name)}"
    return OpenResolution(
        status="ask",
        label=name,
        local_options=local_suggestions,
        web_url=web_url,
    )


def open_target(raw_name: str) -> str:
    """Open a local Windows app, folder, or explicit URL; raise ValueError if ambiguous/missing."""
    if sys.platform != "win32":
        raise RuntimeError("Windows open_target called on non-Windows platform")

    res = resolve_open_target(raw_name)
    if res.status == "url" and res.url:
        os.startfile(res.url)  # noqa: S606
        return res.url
    if res.status == "folder" and res.url:
        os.startfile(res.url)  # noqa: S606
        return res.label
    if res.status == "local" and res.app is not None:
        return launch_installed_app(res.app)
    raise ValueError(f"{raw_name!r} is not installed locally; ask user whether to open Windows search or web")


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
