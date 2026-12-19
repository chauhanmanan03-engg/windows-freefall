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

_NON_ALNUM = re.compile(r"[^a-z0-9\u0900-\u097F\u0A80-\u0AFF]+")

# Friendly app names (English + Hindi/Devanagari transliterations) -> Windows executable / URI / canonical name.
_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "नोटपैड": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "कैलकुलेटर": "calc.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "पेंट": "mspaint.exe",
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
    "एज": "msedge.exe",
    "chrome": "chrome.exe",
    "googlechrome": "chrome.exe",
    "क्रोम": "chrome.exe",
    "गूगलक्रोम": "chrome.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "word": "winword.exe",
    "microsoftword": "winword.exe",
    "excel": "excel.exe",
    "microsoftexcel": "excel.exe",
    "powerpoint": "powerpnt.exe",
    "outlook": "outlook.exe",
    "obs": "obs64.exe",
}

# Canonical names (for Devanagari / phonetic / short spoken app names matched against the installed catalog)
_SPOKEN_CANONICAL: dict[str, str] = {
    "vscode": "visualstudiocode",
    "code": "visualstudiocode",
    "visualstudiocode": "visualstudiocode",
    "विजुअलस्टूडियोकोड": "visualstudiocode",
    "वीएसकोड": "visualstudiocode",
    "विज़ुअलस्टूडियोकोड": "visualstudiocode",
    "ytmusic": "youtubemusic",
    "यूट्यूबम्यूजिक": "youtubemusic",
    "एंटीग्रेविटी": "antigravity",
    "एन्टीग्रेविटी": "antigravity",
    "एंटीग्रेविटीआइडिई": "antigravityide",
    "एंटीग्रेविटीआईडीई": "antigravityide",
    "व्हाट्सएप": "whatsapp",
    "स्पॉटिफाई": "spotify",
    "कैनवा": "canva",
    "आर्डिनो": "arduinoide",
    "arduino": "arduinoide",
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
    "यूट्यूब": "https://www.youtube.com",
    "youtubemusic": "https://music.youtube.com",
    "google": "https://www.google.com",
    "गूगल": "https://www.google.com",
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
    """Normalize an app name (ASCII + Devanagari + Gujarati), stripping separators and suffixes."""
    s = name.strip().lower()
    for suffix in (".exe", ".lnk", ".app", ".cmd"):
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
    """In-memory index of all installed Windows apps (StartApps, Start Menu, Local Programs, Program Files)."""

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

        # 2. Local Programs & Program Files (.exe only — never .cmd scripts)
        prog_dirs: list[Path] = []
        if lp := os.environ.get("LOCALAPPDATA"):
            prog_dirs.append(Path(lp) / "Programs")
        for pf_env in ("ProgramFiles", "ProgramFiles(x86)"):
            if pf := os.environ.get(pf_env):
                prog_dirs.append(Path(pf))

        for base_dir in prog_dirs:
            if not base_dir.is_dir():
                continue
            try:
                for sub in base_dir.iterdir():
                    if not sub.is_dir():
                        continue
                    folder_norm = norm_app_name(sub.name)
                    for exe in sub.glob("*.exe"):
                        stem_low = exe.stem.lower()
                        if stem_low.startswith("unins") or "uninstall" in stem_low or "update" in stem_low:
                            continue
                        # Register both folder name ("Microsoft VS Code" / "antigravity") and exe stem ("Code")
                        if norm_app_name(exe.stem) == folder_norm:
                            add(sub.name, "exe", str(exe))
                        else:
                            add(sub.name, "exe", str(exe))
                            add(exe.stem, "exe", str(exe))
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


def list_installed_apps(limit: int = 80) -> list[str]:
    """Return sorted human-readable names of installed Windows apps for the planner prompt."""
    if sys.platform != "win32":
        return []
    apps = _CATALOG.ensure_loaded(include_start_apps=True)
    seen: set[str] = set()
    names: list[str] = []
    # Prioritize user-facing shortcuts/StartApps/LocalPrograms over noisy system helpers
    priority = {"lnk": 0, "appid": 1, "exe": 2, "uri": 3}
    for a in sorted(apps, key=lambda x: (priority.get(x.kind, 9), x.name.lower())):
        low = a.name.lower()
        if any(skip in low for skip in ("setup", "installer", "redistributable", "documentation", "release notes")):
            continue
        if low not in seen:
            seen.add(low)
            names.append(a.name)
            if len(names) >= limit:
                break
    return names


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
    """Launch a resolved InstalledApp on Windows without console flashes."""
    if sys.platform != "win32":
        raise RuntimeError("Windows launch_installed_app called on non-Windows platform")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if app.kind in {"uri", "lnk"}:
        os.startfile(app.target)  # noqa: S606
    elif app.kind == "exe":
        if app.target.lower().endswith((".cmd", ".bat")):
            subprocess.Popen([app.target], close_fds=True, creationflags=creationflags)
        else:
            subprocess.Popen([app.target], close_fds=True)
    elif app.kind == "appid":
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.target}"], close_fds=True)
    else:
        raise ValueError(f"Unknown app kind {app.kind!r}")
    return app.name


def resolve_open_target(raw_name: str, *, allow_catalog_scan: bool = True, force_web: bool = False) -> OpenResolution:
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

    if force_web:
        web_url = _WEB_ALIASES.get(norm) or f"https://www.google.com/search?q={quote_plus(name)}"
        return OpenResolution(status="url", label=web_url, url=web_url)

    # Canonicalize Hindi/short aliases (e.g. "VS Code" -> "visualstudiocode", "विजुअल स्टूडियो कोड" -> "visualstudiocode")
    canon = _SPOKEN_CANONICAL.get(norm, norm)

    # 2. Known Windows user folders
    if canon in _FOLDER_ALIASES:
        folder = _FOLDER_ALIASES[canon]
        if not folder.exists() and canon in {"desktop", "documents", "pictures"}:
            od = Path.home() / "OneDrive" / folder.name
            if od.exists():
                folder = od
        if folder.exists():
            return OpenResolution(status="folder", label=folder.name, url=str(folder))

    # 3. Direct built-in Windows aliases (Notepad, Calculator, Settings, Chrome, etc.)
    alias_target = _APP_ALIASES.get(canon) or _APP_ALIASES.get(norm)
    if alias_target:
        if alias_target.endswith(":"):
            return OpenResolution(
                status="local",
                label=name,
                app=InstalledApp(name=name, norm=canon, kind="uri", target=alias_target),
            )
        resolved = shutil.which(alias_target) or _find_app_path_registry(alias_target)
        if resolved:
            return OpenResolution(
                status="local",
                label=name,
                app=InstalledApp(name=name, norm=canon, kind="exe", target=resolved),
            )

    # 4. Full Windows installed apps catalog (Start Menu .lnk, exe, StartApps PWAs/UWP)
    if sys.platform == "win32" and allow_catalog_scan:
        apps = _CATALOG.ensure_loaded(include_start_apps=True)
        priority = {"lnk": 0, "exe": 1, "appid": 2, "uri": 3}
        exact_matches = [a for a in apps if a.norm in {norm, canon}]
        if exact_matches:
            # Prefer real .exe / .lnk over .cmd
            exact_matches.sort(
                key=lambda a: (
                    1 if a.target.lower().endswith((".cmd", ".bat")) else 0,
                    priority.get(a.kind, 9),
                )
            )
            best = exact_matches[0]
            return OpenResolution(status="local", label=best.name, app=best)

    # 5. Direct .exe on PATH or App Paths registry (skip .cmd when .exe exists)
    for candidate in (name, f"{canon}.exe", f"{norm}.exe"):
        exe_hit = shutil.which(candidate) or _find_app_path_registry(candidate)
        if exe_hit and not exe_hit.lower().endswith((".cmd", ".bat")):
            return OpenResolution(
                status="local",
                label=name,
                app=InstalledApp(name=name, norm=canon, kind="exe", target=exe_hit),
            )

    # 6. Not found as an exact Windows app -> gather close local matches + web URL, and ASK!
    local_suggestions: list[InstalledApp] = []
    if sys.platform == "win32" and allow_catalog_scan:
        seen_names: set[str] = set()
        for a in _CATALOG.ensure_loaded(include_start_apps=True):
            if canon in a.norm or a.norm in canon:
                if a.name.lower() not in seen_names:
                    seen_names.add(a.name.lower())
                    local_suggestions.append(a)
                if len(local_suggestions) >= 3:
                    break

    web_url = _WEB_ALIASES.get(canon) or _WEB_ALIASES.get(norm) or f"https://www.google.com/search?q={quote_plus(name)}"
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
