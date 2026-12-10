# Build the COS AI desktop installers on Windows (PowerShell), pointed at your server.
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -Server https://172.16.5.123
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -Server https://172.16.5.123 -NsisOnly
#
# Runbook: docs/runbooks/desktop-build-macos-windows.md
#
# Needs (one time): Git, Node.js 20+, Python 3.10+ (3.12 recommended), Rust 1.90+ (rustup, MSVC
# toolchain), and the "Desktop development with C++" workload of Visual Studio Build Tools.
# WebView2 ships with Windows 10/11.
# Output: apps\desktop\src-tauri\target\release\bundle\{nsis,msi}\ - copy that bundle folder to the
# Linux PC and publish with: scripts/deploy.sh release --version <version> --from <folder>
#
# -NsisOnly skips the .msi (the WiX tool it needs requires the VBScript Windows feature, which
# Windows 11 24H2 can have turned off).
#
# Update signing: copy cos-updater.key and cos-updater.key.pub from the PC that built the previous
# release to %USERPROFILE%\.tauri\ first, so every platform's updates are signed with the same key.
# Without it the installers still work; only in-app updates are skipped for this build.
#
# Code signing (optional): set WINDOWS_CERTIFICATE_THUMBPRINT to the SHA-1 thumbprint of a code
# signing certificate in the current user's certificate store. Unsigned installers work, but
# SmartScreen shows "Windows protected your PC" (More info > Run anyway).
param(
  [Parameter(Mandatory = $true)][string]$Server,
  [switch]$NsisOnly
)
$ErrorActionPreference = "Stop"
$Server = $Server.TrimEnd("/")
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root
$Bundle = "apps\desktop\src-tauri\target\release\bundle"

# $ErrorActionPreference does not stop on a failing native command (npm, pip, cargo), so check.
function Invoke-Native {
  param([Parameter(Mandatory = $true)][scriptblock]$Command, [string]$What = "command")
  & $Command
  if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

# ---- Prerequisites
foreach ($tool in "node", "npm", "cargo", "rustc") {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed (see the comments at the top of this script)" }
}
$NodeMajor = [int](node -p "process.versions.node.split('.')[0]")
if ($NodeMajor -lt 20) { throw "Node.js $NodeMajor found; 20 or newer is needed" }
if ((rustc --version) -match '^rustc 1\.(\d+)') {
  if ([int]$Matches[1] -lt 90) { throw "Rust 1.$($Matches[1]) found; 1.90 or newer is needed (rustup update stable)" }
}

# True when the given Python command is 3.10+. Probes run with "Continue": under "Stop", Windows
# PowerShell 5.1 turns a native command's stderr (e.g. "No suitable Python runtime found") into
# a terminating error even when it is redirected.
function Test-Python3_10 {
  param([string[]]$Cmd)
  $ErrorActionPreference = "Continue"
  if (-not (Get-Command $Cmd[0] -ErrorAction SilentlyContinue)) { return $false }
  $rest = @($Cmd | Select-Object -Skip 1)
  & $Cmd[0] @rest -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>&1 | Out-Null
  return ($LASTEXITCODE -eq 0)
}

# Python 3.10+: prefer the py launcher, then python. (The Microsoft Store "python" stub fails the check.)
$PyCmd = $null
foreach ($cand in @(@("py", "-3.12"), @("py", "-3.11"), @("py", "-3.10"), @("py", "-3"), @("python"))) {
  if (Test-Python3_10 $cand) { $PyCmd = $cand; break }
}
if (-not $PyCmd) { throw "Python 3.10+ is not installed (https://www.python.org/downloads/windows/)" }

$Version = (Get-Content "apps\desktop\src-tauri\tauri.conf.json" -Raw | ConvertFrom-Json).version
Write-Host "==> Building COS AI desktop v$Version for Windows x64"

Write-Host "==> Installing JavaScript dependencies"
Invoke-Native { npm ci --no-audit --no-fund } "npm ci"

Write-Host "==> Preparing the Python runtime"
$Venv = Join-Path $Root "apps\desktop\runtime\.venv"
$Py = Join-Path $Venv "Scripts\python.exe"
if ((Test-Path $Py) -and -not (Test-Python3_10 @($Py))) {
  Write-Host "Recreating the venv (it was made with Python < 3.10)"
  Remove-Item -Recurse -Force $Venv
}
if (-not (Test-Path $Py)) {
  $pyArgs = @($PyCmd | Select-Object -Skip 1) + @("-m", "venv", $Venv)
  Invoke-Native { & $PyCmd[0] @pyArgs } "creating the Python venv"
}
Invoke-Native { & $Py -m pip install --quiet --upgrade pip } "pip upgrade"
Invoke-Native { & $Py -m pip install --quiet -e "apps\desktop\runtime[build]" } "installing the runtime"

# ---- Old installers are removed first: Tauri never cleans the bundle folder, and a stale
# installer from an earlier version must not end up in this release.
if (Test-Path $Bundle) { Remove-Item -Recurse -Force $Bundle }
Invoke-Native { & $Py apps\desktop\runtime\build_sidecar.py } "building the runtime sidecar"

$Key = Join-Path $env:USERPROFILE ".tauri\cos-updater.key"
$Signed = (Test-Path $Key) -and (Test-Path "$Key.pub")
# Only the public key (e.g. a CI build): the app checks updates against it; the installer is
# signed for the updater later, on the machine with the private key (scripts/sign_desktop_updates.sh).
$PubOnly = (-not $Signed) -and (Test-Path "$Key.pub")
$Targets = if ($NsisOnly) { @("nsis") } else { @("nsis", "msi") }
$Override = @{
  bundle  = @{ createUpdaterArtifacts = $Signed; targets = $Targets }
  plugins = @{ updater = @{ endpoints = @("$Server/releases/desktop/latest.json") } }
}
if ($Signed -or $PubOnly) { $Override.plugins.updater.pubkey = (Get-Content "$Key.pub" -Raw).Trim() }
if ($env:WINDOWS_CERTIFICATE_THUMBPRINT) {
  $Override.bundle.windows = @{ certificateThumbprint = $env:WINDOWS_CERTIFICATE_THUMBPRINT }
} else {
  Write-Warning "WINDOWS_CERTIFICATE_THUMBPRINT is not set: installers are not code-signed (SmartScreen will warn)."
}
$OverridePath = Join-Path $env:TEMP "cos-tauri-override.json"
# UTF-8 without a BOM: Windows PowerShell's "Set-Content -Encoding UTF8" writes a BOM, which the
# Tauri CLI's JSON parser rejects.
[System.IO.File]::WriteAllText($OverridePath, ($Override | ConvertTo-Json -Depth 6), (New-Object System.Text.UTF8Encoding $false))

Write-Host "==> Building the app (first build takes a while)"
if ($Signed) {
  $env:TAURI_SIGNING_PRIVATE_KEY = Get-Content $Key -Raw
  # PowerShell removes a variable set to "", so if the build asks for the key password, press Enter.
  $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = ""
} elseif ($PubOnly) {
  Write-Host "Only the public update key is here: sign the installer later with scripts/sign_desktop_updates.sh."
} else {
  Write-Warning "No update signing key at ${Key}: building without in-app updates."
}
try {
  Invoke-Native { npm run build -w "@cos/desktop" -- --config $OverridePath } "tauri build"
} finally {
  Remove-Item $OverridePath -ErrorAction SilentlyContinue
  Remove-Item Env:\TAURI_SIGNING_PRIVATE_KEY -ErrorAction SilentlyContinue
}

Write-Host ""
Write-Host "Installers (v$Version):"
Get-ChildItem -Recurse $Bundle -Include *.exe, *.msi, *.sig | ForEach-Object { $_.FullName }
Write-Host "Copy the folder $Bundle to the Linux PC, then run:"
Write-Host "  scripts/deploy.sh release --version $Version --from <copied folder>"
