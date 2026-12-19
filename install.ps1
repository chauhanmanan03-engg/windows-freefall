<#
.SYNOPSIS
  One-step Windows installer for Windows Freefall (Python brain + native Rust Windows client).

.DESCRIPTION
  Installs Windows Freefall into %LOCALAPPDATA%\Programs\Freefall with no administrator
  privileges required:
    1. Clones or uses the local windows-freefall checkout.
    2. Creates a Python 3.13 (or 3.12 / 3.11) virtual environment in .venv and installs
       freefall with voice (and local-stt on Python 3.12-3.13).
    3. Ensures Rust is available (defaults to x86_64-pc-windows-gnu when Visual Studio
       C++ Build Tools are not installed) and builds freefall-windows.exe.
    4. Stages binaries, launchers, and brain junctions into %LOCALAPPDATA%\Programs\Freefall.
    5. Adds bin\ to User PATH and creates Start Menu + Desktop shortcuts.

.EXAMPLE
  irm https://raw.githubusercontent.com/chauhanmanan03-engg/windows-freefall/main/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -Provider gemini:gemini-3-flash-preview
#>
param(
  [string] $RepoUrl = "https://github.com/chauhanmanan03-engg/windows-freefall.git",
  [string] $SourceDir = (Join-Path $env:USERPROFILE "windows-freefall"),
  [string] $InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\Freefall"),
  [string] $Provider = "",
  [switch] $SkipLocalStt,
  [switch] $SkipShortcuts,
  [switch] $NoBuild
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Write-Step([string] $Message) {
  Write-Host "`n==> $Message" -ForegroundColor Cyan
}

function Invoke-Git {
  param([string[]] $GitArgs)
  & git @GitArgs
  if ($LASTEXITCODE -ne 0 -and $env:SSL_CERT_FILE) {
    Write-Host "Retrying git with OpenSSL backend..." -ForegroundColor Yellow
    & git -c http.sslBackend=openssl @GitArgs
  }
  if ($LASTEXITCODE -ne 0) {
    throw "git $($GitArgs -join ' ') failed with exit code $LASTEXITCODE"
  }
}

function Find-CompatiblePython {
  foreach ($ver in @("3.13", "3.12", "3.11")) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
      try {
        $out = & py "-$ver" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}|{sys.executable}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
          $parts = ($out | Select-Object -First 1).ToString().Trim().Split('|', 2)
          if ($parts.Count -eq 2 -and (Test-Path $parts[1])) {
            return @{ Version = $parts[0]; Exe = $parts[1]; LauncherArg = "-$ver" }
          }
        }
      } catch {}
    }
  }

  foreach ($cmd in @("python", "python3")) {
    $found = Get-Command $cmd -ErrorAction SilentlyContinue
    if ($found) {
      try {
        $out = & $found.Source -c "import sys; ok = (3, 11) <= sys.version_info[:2] <= (3, 13); print(f'{sys.version_info.major}.{sys.version_info.minor}|{sys.executable}|{int(ok)}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
          $parts = ($out | Select-Object -First 1).ToString().Trim().Split('|', 3)
          if ($parts.Count -eq 3 -and $parts[2] -eq "1" -and (Test-Path $parts[1])) {
            return @{ Version = $parts[0]; Exe = $parts[1]; LauncherArg = "" }
          }
        }
      } catch {}
    }
  }

  return $null
}

function Test-MsvcInstalled {
  $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
  if (-not (Test-Path $vswhere)) { return $false }
  $path = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath 2>$null
  return [bool]($path -and $path.Trim())
}

function Ensure-Cargo {
  $cargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
  if ($cargoCmd) { return $cargoCmd.Source }

  $userCargo = Join-Path $env:USERPROFILE ".cargo\bin\cargo.exe"
  if (Test-Path $userCargo) {
    $env:PATH = "$(Join-Path $env:USERPROFILE '.cargo\bin');$env:PATH"
    return $userCargo
  }

  Write-Step "Rust not found; installing Rustup toolchain"
  $hostTuple = if (Test-MsvcInstalled) { "x86_64-pc-windows-msvc" } else { "x86_64-pc-windows-gnu" }
  Write-Host "Selected Rust host target: $hostTuple"
  $rustupInit = Join-Path $env:TEMP "rustup-init-freefall.exe"
  $ProgressPreference = "SilentlyContinue"
  Invoke-WebRequest -Uri "https://win.rustup.rs/x86_64" -OutFile $rustupInit -UseBasicParsing
  try {
    & $rustupInit -y --default-host $hostTuple --default-toolchain stable --profile minimal
    if ($LASTEXITCODE -ne 0) {
      throw "rustup-init failed with exit code $LASTEXITCODE"
    }
  } finally {
    Remove-Item $rustupInit -Force -ErrorAction SilentlyContinue
  }

  $env:PATH = "$(Join-Path $env:USERPROFILE '.cargo\bin');$env:PATH"
  if (-not (Test-Path $userCargo)) {
    throw "cargo.exe was not found after installing Rustup"
  }
  return $userCargo
}

# 1. Resolve repository checkout
Write-Step "Preparing Windows Freefall source"
$RepoDir = $PSScriptRoot
$inRepo = $RepoDir -and (Test-Path (Join-Path $RepoDir "pyproject.toml")) -and (Test-Path (Join-Path $RepoDir "clients\Cargo.toml"))
if (-not $inRepo) {
  $RepoDir = $SourceDir
  if (Test-Path (Join-Path $RepoDir ".git")) {
    Write-Host "Updating existing repository at $RepoDir"
    Invoke-Git @("-C", $RepoDir, "pull", "--ff-only")
  } else {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
      throw "Git is required. Install Git for Windows (winget install Git.Git) and re-run."
    }
    Write-Host "Cloning $RepoUrl into $RepoDir"
    Invoke-Git @("clone", $RepoUrl, $RepoDir)
  }
} else {
  Write-Host "Using local repository at $RepoDir"
}

# 2. Ensure Python 3.11-3.13 and set up .venv
Write-Step "Setting up Python brain environment"
$py = Find-CompatiblePython
if (-not $py) {
  $winget = Get-Command winget -ErrorAction SilentlyContinue
  if (-not $winget) {
    throw "Python 3.12 or 3.13 is required. Install Python 3.13 from python.org and re-run."
  }
  Write-Host "Installing Python 3.13 via winget..."
  & winget install --id Python.Python.3.13 -e --source winget --accept-package-agreements --accept-source-agreements
  if ($LASTEXITCODE -ne 0) {
    throw "Failed to install Python 3.13 via winget."
  }
  $py = Find-CompatiblePython
  if (-not $py) {
    throw "Python 3.13 was installed, but could not be located in this shell. Open a new PowerShell window and re-run."
  }
}
Write-Host "Using Python $($py.Version): $($py.Exe)"

$VenvDir = Join-Path $RepoDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
  & $py.Exe -m venv $VenvDir
  if ($LASTEXITCODE -ne 0) { throw "Failed to create virtual environment at $VenvDir" }
}

& $VenvPython -m pip install --upgrade pip --quiet
$extras = if (-not $SkipLocalStt -and ($py.Version -eq "3.12" -or $py.Version -eq "3.13")) {
  "voice,local-stt,gui"
} else {
  "voice,gui"
}
Write-Host "Installing freefall[$extras]..."
& $VenvPython -m pip install -e "$RepoDir[$extras]"
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# 3. Build native Windows client (freefall-windows.exe)
$TargetDir = if ($RepoDir.Length -gt 60) { "C:\ft" } else { Join-Path $RepoDir "clients\target" }
$BuiltExe = Join-Path $TargetDir "release\freefall-windows.exe"

if (-not $NoBuild -or -not (Test-Path $BuiltExe)) {
  Write-Step "Building native Windows client (freefall-windows.exe)"
  $cargo = Ensure-Cargo
  $prevTargetDir = $env:CARGO_TARGET_DIR
  $prevCheckRevoke = $env:CARGO_HTTP_CHECK_REVOKE
  $prevCainfo = $env:CARGO_HTTP_CAINFO
  try {
    $env:CARGO_TARGET_DIR = $TargetDir
    if ($env:SSL_CERT_FILE) {
      $env:CARGO_HTTP_CAINFO = $env:SSL_CERT_FILE
      $env:CARGO_HTTP_CHECK_REVOKE = "false"
    }
    & $cargo build --locked --release --manifest-path (Join-Path $RepoDir "clients\Cargo.toml") -p freefall-windows --bin freefall-windows
    if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }
  } finally {
    $env:CARGO_TARGET_DIR = $prevTargetDir
    $env:CARGO_HTTP_CHECK_REVOKE = $prevCheckRevoke
    $env:CARGO_HTTP_CAINFO = $prevCainfo
  }
}

if (-not (Test-Path $BuiltExe)) {
  throw "Expected client binary not found at $BuiltExe"
}

# 4. Stage per-user installation under %LOCALAPPDATA%\Programs\Freefall
Write-Step "Installing to $InstallDir"
$BinDir = Join-Path $InstallDir "bin"
$BrainDir = Join-Path $InstallDir "brain"
New-Item -ItemType Directory -Force -Path $BinDir, $BrainDir | Out-Null

Copy-Item -LiteralPath $BuiltExe -Destination (Join-Path $BinDir "freefall-windows.exe") -Force

$PkgDir = Join-Path $RepoDir "clients\windows\packaging"
foreach ($rel in @("freefall.cmd", "freefall-brain.cmd", "bin\freefall-brain.cmd")) {
  $text = [IO.File]::ReadAllText((Join-Path $PkgDir $rel)) -replace "`r?`n", "`r`n"
  [IO.File]::WriteAllText((Join-Path $InstallDir $rel), $text, [Text.Encoding]::ASCII)
}
[IO.File]::WriteAllText(
  (Join-Path $BinDir "freefall.cmd"),
  "@echo off`r`n`"%~dp0..\brain\python\python.exe`" -I -B -m freefall.cli %*`r`n",
  [Text.Encoding]::ASCII
)
[IO.File]::WriteAllText(
  (Join-Path $BinDir "freefall-app.cmd"),
  "@echo off`r`nstart `"`" `"%~dp0..\brain\python\pythonw.exe`" -I -B -m freefall.gui %*`r`n",
  [Text.Encoding]::ASCII
)

# Link brain\python and brain\Lib to .venv so freefall-windows auto-starts the brain cleanly
$BrainPy = Join-Path $BrainDir "python"
$BrainLib = Join-Path $BrainDir "Lib"
if (Test-Path $BrainPy) { cmd /c rmdir "$BrainPy" 2>$null | Out-Null }
if (Test-Path $BrainLib) { cmd /c rmdir "$BrainLib" 2>$null | Out-Null }
cmd /c mklink /J "$BrainPy" (Join-Path $VenvDir "Scripts") | Out-Null
cmd /c mklink /J "$BrainLib" (Join-Path $VenvDir "Lib") | Out-Null
Copy-Item -LiteralPath (Join-Path $VenvDir "pyvenv.cfg") -Destination (Join-Path $BrainDir "pyvenv.cfg") -Force

# 5. Update User PATH
Write-Step "Updating User PATH and shortcuts"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$parts = @()
if ($userPath) { $parts = $userPath -split ';' | Where-Object { $_ -ne "" } }
if ($parts -notcontains $BinDir) {
  [Environment]::SetEnvironmentVariable("Path", (($parts + $BinDir) -join ';'), "User")
  Write-Host "Added $BinDir to User PATH"
} else {
  Write-Host "$BinDir is already in User PATH"
}

if (-not $SkipShortcuts) {
  $ws = New-Object -ComObject WScript.Shell
  $pythonw = Join-Path $BrainPy "pythonw.exe"
  $targets = @(
    (Join-Path ([Environment]::GetFolderPath("Programs")) "Freefall.lnk"),
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "Freefall.lnk")
  )
  foreach ($lnk in $targets) {
    $sc = $ws.CreateShortcut($lnk)
    $sc.TargetPath = $pythonw
    $sc.Arguments = "-I -B -m freefall.gui"
    $sc.WorkingDirectory = $InstallDir
    $sc.Hotkey = "Ctrl+Alt+F"
    $sc.Description = "Freefall - Voice & Screen AI Companion (Ctrl+Alt+F)"
    $sc.Save()
    Write-Host "Created shortcut: $lnk (Hotkey: Ctrl+Alt+F)"
  }
  $startupDir = [Environment]::GetFolderPath("Startup")
  if ($startupDir) {
    $startupLnk = Join-Path $startupDir "Freefall.lnk"
    $sc = $ws.CreateShortcut($startupLnk)
    $sc.TargetPath = $pythonw
    $sc.Arguments = "-I -B -m freefall.gui --tray"
    $sc.WorkingDirectory = $InstallDir
    $sc.Description = "Start Freefall quietly in System Tray for instant Ctrl+Space voice access"
    $sc.Save()
    Write-Host "Created Startup shortcut: $startupLnk"
  }
}

# 6. Optional default provider config (never stores API keys)
if ($Provider) {
  $cfgDir = Join-Path $env:USERPROFILE ".config\freefall"
  $cfgFile = Join-Path $cfgDir "config.toml"
  New-Item -ItemType Directory -Force -Path $cfgDir | Out-Null
  $cfgLines = @("provider = `"$Provider`"", "decider = `"local`"")
  if ($Provider -like "gemini:*") {
    $cfgLines += 'stt = "gemini:gemini-transcribe-1"'
  }
  [IO.File]::WriteAllText($cfgFile, ($cfgLines -join "`n") + "`n", [Text.Encoding]::UTF8)
  Write-Host "Wrote provider configuration to $cfgFile (keys are read from environment variables only)"
}

# 7. Verify installation
Write-Step "Running freefall doctor"
& (Join-Path $BinDir "freefall.cmd") doctor

Write-Host "`nInstallation complete!" -ForegroundColor Green
Write-Host "Open a new terminal to use 'freefall' and 'freefall-windows', or launch 'Freefall' from your Desktop / Start Menu."
Write-Host "Set an API key in your Windows environment before using a hosted model, for example:"
Write-Host '  [Environment]::SetEnvironmentVariable("GEMINI_API_KEY", "YOUR_KEY", "User")'
