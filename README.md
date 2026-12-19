<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-logo-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-logo-light.png">
    <img src="assets/freefall-logo-light.png" alt="Windows Freefall" width="320">
  </picture>
</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-0078D6?logo=windows" alt="Windows 10 / 11 x64">
  <img src="https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?logo=python&logoColor=white" alt="Python 3.11-3.13">
  <img src="https://img.shields.io/badge/Rust-Native%20Client-black?logo=rust" alt="Rust Native Client">
</p>

<p align="center"><b>An open-source Windows clone of OpenAI Skydive. Speak or type — it sees, points, and clicks across your Windows desktop.</b></p>

<p align="center">
  <img src="assets/freefall-hook-talk-small.gif" alt="Freefall watching the screen and responding to a spoken or typed command" width="420">
</p>

**Windows Freefall** brings an **OpenAI Skydive-style** real-time voice & vision agent to **Windows 10 and Windows 11**, open-source and model-agnostic (Google Gemini, OpenAI, Anthropic, OpenRouter, or local Ollama).

Built for Skydive-speed daily usability on Windows:
- **⚡ Turbo Mode (Default — Zero Popups, Skydive Speed)**: Executes with `minimal` thinking latency, continuous background `2 fps` screen streaming (`0 ms` frame readiness), capped waits (`<= 350 ms`), and **zero interruption popups** (`confirmations=False`). Multi-step requests like opening YouTube and saying *"Venom Stack"* batch actions smoothly in one turn.
- **Skydive-Style Light Frosted UI + Visual Overlay**: Compact top-center control pill (`Ctrl+Space` / `Ctrl+Shift+Space`) plus a click-through visual target/annotation overlay (`WDA_EXCLUDEFROMCAPTURE`, invisible to screenshots).
- **Full Windows Installed-Apps Awareness (`shell:AppsFolder` + Start Menu + `.exe`)**: Indexes all installed local Windows apps and feeds the catalog directly into the planner. Commands like *"Visual Studio Code खोल दो"*, *"Anti-Gravity"*, or *"YouTube Music खोलो"* launch your **local Windows app** immediately (~15 ms). Opens the web **only** when explicitly asked (e.g., *"वेब पर खोलो"* / *"on web"*), and asks cleanly if a bare app (like *"YouTube"*) isn't installed locally.
- **Best Working Gemini Thinking + Voice Stack**: Defaults to `gemini:gemini-3-flash-preview` (with resilient automatic fallback to `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`), paired with `gemini-transcribe-1` (~620 ms multilingual English/Hindi voice recognition) and `0 ms` local safety checks (`decider = "local"`).
- **Zero Unnecessary Popups**: Routine opens, clicks, typing, shortcuts, and continuous automation execute smoothly without popup prompts blocking you.

---

## Quick Install on Windows 10 / 11

No administrator privileges or Visual Studio install required. Run one command in **PowerShell**:

```powershell
irm https://raw.githubusercontent.com/chauhanmanan03-engg/windows-freefall/main/install.ps1 | iex
```

Or clone the repository and run the installer locally:

```powershell
git clone https://github.com/chauhanmanan03-engg/windows-freefall.git
cd windows-freefall
.\install.ps1
```

### What `install.ps1` sets up for you

1. Locates Python 3.13 / 3.12 / 3.11 (or installs Python 3.13 via `winget` if missing) and builds an isolated `.venv` with GUI, voice, and local ONNX speech-to-text (`local-stt`) support.
2. Ensures Rust is installed (automatically uses the self-contained `x86_64-pc-windows-gnu` toolchain when Visual Studio Build Tools are absent) and compiles `freefall-windows.exe` in release mode.
3. Stages the runtime under `%LOCALAPPDATA%\Programs\Freefall` so both `freefall-app` (the floating Skydive-style desktop UI) and `freefall-windows` run out of the box.
4. Adds `freefall-app`, `freefall`, `freefall-windows`, and `freefall-brain` to your User `PATH`.
5. Creates **Start Menu** and **Desktop** shortcuts (`Freefall`) that launch the floating desktop app directly with no console window.

> **Installer options:**
> - `.\install.ps1 -Provider gemini:gemini-3-flash-preview` — pre-configures `~/.config/freefall/config.toml` for Gemini 3 Flash Preview + `gemini-transcribe-1` (never writes API keys to disk).
> - `.\install.ps1 -SkipLocalStt` — skips the ~120 MB offline ONNX speech dependencies.
> - `.\install.ps1 -SkipShortcuts` — installs CLI tools without Start Menu/Desktop icons.

---

## Configure Your AI Provider (No Keys Stored in Repo)

API keys are read strictly from environment variables and are **never** written into project files or configs. Pick any provider:

### Google Gemini (Recommended)

```powershell
# Save your key in Windows User environment variables (persists across terminals and shortcuts)
[Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY", "User")
```

Configure Gemini (`gemini-3-flash-preview` + `gemini-transcribe-1` + `0 ms` local decider) in `%USERPROFILE%\.config\freefall\config.toml`:

```toml
provider = "gemini:gemini-3-flash-preview"
decider = "local"
stt = "gemini:gemini-transcribe-1"
```

### Other Supported Providers

Set the environment variable for whichever service you prefer:

| Provider | Environment Variable | Example `--provider` flag |
|---|---|---|
| Google Gemini | `GEMINI_API_KEY` | `gemini:gemini-3-flash-preview` |
| OpenAI | `OPENAI_API_KEY` | `openai:gpt-5.4` |
| Anthropic | `ANTHROPIC_API_KEY` | `anthropic:claude-haiku-5-5` |
| OpenRouter | `OPENROUTER_API_KEY` | `openrouter:google/gemini-3.1-flash-lite` |
| DeepSeek | `DEEPSEEK_API_KEY` | `deepseek:deepseek-flash` |
| Local Ollama / vLLM / LM Studio | *(no key required)* | `ollama:qwen2.5vl` |

Verify your environment, displays, microphone, and provider keys anytime:

```powershell
freefall doctor
```

---

## Architecture & How It Works

<p align="center">
  <img src="assets/freefall-feature-how-it-works.png" alt="How Freefall works: screen stream and voice feed a planner model, a fast decision model handles quick checks, and each command passes through a safety gate before execution.">
</p>

1. **Change-Gated Screen Capture (`Windows.Graphics.Capture`)**: Streams only changed frames of your primary display (or a single app's windows in Private mode) with timestamps.
2. **Line-by-Line Streaming Execution**: The planner emits one command per line (`click`, `type`, `press`, `scroll`, `open`, `done`), dispatching the first action while later steps are still generating.
3. **Typed Safety Decider & Gate**: Quick binary checks ("is this risky?", "is the step complete?") run through a fast decider backend, while risky actions (sending messages, deleting, payments, credentials, shell shortcuts) always ask for confirmation.
4. **Instant Local Commands**: Simple requests such as `"scroll down"`, `"next tab"`, `"zoom in"`, `"click"`, and `"open notepad"` execute in ~1 ms locally without calling any LLM.

---

## Usage on Windows

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freefall-readme-hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freefall-readme-hero-light.png">
    <img src="assets/freefall-readme-hero-light.png" alt="Voice or text command locating and clicking a UI element">
  </picture>
</p>

### 1. Desktop App (Recommended — Light Skydive-Style Floating Companion)
Double-click **Freefall** on your Desktop or Start Menu — or press **`Ctrl + Alt + F`** anywhere in Windows (and Freefall starts quietly in your System Tray on login):

- **Run without opening the window**:
  - **Hold `Ctrl + Space`** anywhere, speak a command (like *"Open Notepad"*), and release to run immediately.
  - **Tap `Ctrl + Shift + Space`** anywhere to speak once — it automatically detects when you stop talking and executes right away.
  - Or toggle **Auto Voice: On** inside the card for continuous hands-free commands.
- **Instant Local Execution (~15 ms)**: Commands like *"Visual Studio Code खोल दो"*, *"Open Notepad"*, *"Open YouTube Music"*, *"Open Downloads"*, *"Scroll down"*, and *"Next tab"* launch local apps or desktop actions immediately without web-search mistakes.
- **⚡ Turbo Mode (Zero Popups)**: Runs at full Skydive speed with zero confirmation popups and continuous background screen streaming. Pressing **`Esc` twice** still stops everything immediately.

### 2. Native Windows Client (`freefall-windows`)
```powershell
# Safe dry-run (plans steps and reports what it would do without clicking)
freefall-windows --text "check what window is open"

# Background mode scoped strictly to one app via Windows UI Automation
freefall-windows --mode background --private notepad --text "type Hello from Freefall"

# Instant local command (no API call needed)
freefall-windows --text "scroll down"
```

### 3. Python CLI (`freefall`)
```powershell
# Offline scripted demo (no API key or network needed)
freefall run --provider fake:demo --decider local --text "show me a dry run"

# Live microphone voice session
freefall run --live --voice

# Start the brain server manually on ws://127.0.0.1:8765
freefall serve

# Start the local MCP server for Claude Code / Cursor / Codex
freefall mcp
```

---

## Operating Modes & Safety

<p align="center">
  <img src="assets/freefall-feature-modes.png" alt="Dry-run, Background, and Drive modes with Esc-twice kill switch">
</p>

- **Dry-run (default)**: Captures the screen and plans every click and keystroke without injecting input.
- **Background (`--mode background --private APP`)**: Interacts with the bound application's controls through Windows UI Automation (`InvokePattern`, `ValuePattern`, `SetFocus`) without moving your mouse pointer.
- **Guide (`--mode guide`)**: Explains how to accomplish a task without clicking or typing.
- **Esc twice stops everything**: Pressing `Esc` twice within 1 second immediately halts the agent and releases any held keys or mouse buttons (`WH_KEYBOARD_LL` / `WH_MOUSE_LL` hooks). *Note: Windows blocks non-elevated hooks while an administrator window is focused.*
- **Password protection**: Fields marked `IsPassword` by UI Automation are never read, logged, or sent to any model.
- **Windows Terminal guard**: `--private WindowsTerminal` is refused because tabs can host other shells; launch a standalone `conhost.exe powershell` window when automating a terminal.

---

## Offline Voice (On-Device Speech-to-Text)

Download an ONNX speech model once to transcribe push-to-talk audio completely offline on your laptop:

```powershell
freefall speech-model install parakeet:v3
freefall speech-model status
```

Supported offline models: `parakeet:v3` (670 MB, 25 European languages), `canary:180m-flash` (580 MB, EN/FR/DE/ES), `whisper:small` (250 MB, 99 languages), `whisper:turbo` (1.1 GB, 99 languages).

---

## Freefall for Windows vs OpenAI Skydive

<p align="center">
  <img src="assets/freefall-feature-compare.png" alt="Freefall compared with closed-source desktop agents on license, models, platform support, and cost">
</p>

| Feature | Windows Freefall | OpenAI Skydive |
|---|---|---|
| **Open Source & Free** | Yes (MIT) — bring your own API key or run local Ollama | Closed-source ($100–$200/mo ChatGPT Pro / Business) |
| **Native Windows 10/11** | Full floating Skydive UI, System Tray, Startup, `SendInput`, `AppsFolder` PWAs | macOS first; Windows limited / rolling out |
| **Voice Hotkeys** | Hold `Ctrl+Space`, Tap `Ctrl+Shift+Space`, `Ctrl+Alt+F`, Auto Voice VAD | `Ctrl+Space` |
| **Models** | Gemini (`3-flash-preview`, `3.5-flash-lite`, `3.1-flash-lite`), OpenAI, Anthropic, OpenRouter, Ollama | OpenAI only |
| **Visual Screen Overlay** | Click-through target rings, circles, highlights, arrows (`WDA_EXCLUDEFROMCAPTURE`) | On-screen annotations & cursor |
| **Speed & Control** | ⚡ Turbo Mode (zero popups, `2 fps` continuous stream), `Esc` ×2, click takeover | Skydive Fast/Fastest modes, `Esc` ×2 |

---

## Running Tests & Uninstall

Run the Windows-compatible tests from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/test_windows_*.py tests/test_msi_*.py
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-windows -p freefall-client-core -p freefall-protocol
```

To remove the installed binaries, `PATH` entry, and Start Menu / Desktop shortcuts:

```powershell
.\uninstall.ps1
```

---

## Upstream & License

- **Original project**: [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall)
- **License**: [MIT](LICENSE)
