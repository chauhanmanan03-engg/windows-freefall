<#
.SYNOPSIS
  Removes Windows Freefall shortcuts, User PATH entry, and %LOCALAPPDATA%\Programs\Freefall.
#>
param(
  [string] $InstallDir = (Join-Path $env:LOCALAPPDATA "Programs\Freefall")
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$BinDir = Join-Path $InstallDir "bin"

foreach ($lnk in @(
  (Join-Path ([Environment]::GetFolderPath("Programs")) "Freefall.lnk"),
  (Join-Path ([Environment]::GetFolderPath("Desktop")) "Freefall.lnk"),
  (Join-Path ([Environment]::GetFolderPath("Startup")) "Freefall.lnk")
)) {
  if (Test-Path -LiteralPath $lnk) {
    Remove-Item -LiteralPath $lnk -Force
    Write-Host "Removed shortcut: $lnk"
  }
}

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath) {
  $filtered = ($userPath -split ';') | Where-Object { $_ -ne "" -and $_ -ne $BinDir }
  [Environment]::SetEnvironmentVariable("Path", ($filtered -join ';'), "User")
  Write-Host "Removed $BinDir from User PATH"
}

if (Test-Path -LiteralPath $InstallDir) {
  # Remove directory junctions safely before deleting the folder
  foreach ($j in @((Join-Path $InstallDir "brain\python"), (Join-Path $InstallDir "brain\Lib"))) {
    if (Test-Path -LiteralPath $j) {
      cmd /c rmdir "$j" 2>$null | Out-Null
    }
  }
  Remove-Item -LiteralPath $InstallDir -Recurse -Force
  Write-Host "Removed install directory: $InstallDir"
}

Write-Host "Windows Freefall uninstalled. Your API keys and source repository were left untouched." -ForegroundColor Green
