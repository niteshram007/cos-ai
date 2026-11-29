# Build the COS AI desktop installers on Windows (PowerShell), pointed at your server.
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_desktop.ps1 -Server https://172.16.5.123
#
# Needs (one time): Git, Node.js 20+, Python 3.12, Rust (rustup, MSVC toolchain), and the
# "Desktop development with C++" workload of Visual Studio Build Tools. WebView2 ships with
# Windows 10/11.
# Output: apps\desktop\src-tauri\target\release\bundle\{nsis,msi}\ — copy those folders to the Linux
# PC and publish with: scripts/deploy.sh release --version <version> --from <folder>
#
# Update signing: copy ~/.tauri/cos-updater.key from the PC that built the Linux app to
# %USERPROFILE%\.tauri\cos-updater.key first, so every platform's updates are signed with the same
# key. Without it the installers still work; only in-app updates are skipped for this build.
param([Parameter(Mandatory = $true)][string]$Server)
$ErrorActionPreference = "Stop"
$Server = $Server.TrimEnd("/")
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

foreach ($tool in "node", "npm", "python", "cargo") {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed (see the comments at the top of this script)" }
}

Write-Host "==> Installing JavaScript dependencies"
npm ci --no-audit --no-fund

Write-Host "==> Preparing the Python runtime"
$Venv = Join-Path $Root "apps\desktop\runtime\.venv"
if (-not (Test-Path $Venv)) { python -m venv $Venv }
$Py = Join-Path $Venv "Scripts\python.exe"
& $Py -m pip install --quiet --upgrade pip
& $Py -m pip install --quiet -e "apps\desktop\runtime[build]"
& $Py apps\desktop\runtime\build_sidecar.py

$Key = Join-Path $env:USERPROFILE ".tauri\cos-updater.key"
$Signed = Test-Path $Key
$Override = @{
  bundle  = @{ createUpdaterArtifacts = $Signed; targets = @("nsis", "msi") }
  plugins = @{ updater = @{ endpoints = @("$Server/releases/desktop/latest.json") } }
}
if ($Signed) { $Override.plugins.updater.pubkey = (Get-Content "$Key.pub" -Raw).Trim() }
$OverridePath = Join-Path $env:TEMP "cos-tauri-override.json"
$Override | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 $OverridePath

Write-Host "==> Building the app (first build takes a while)"
if ($Signed) {
  $env:TAURI_SIGNING_PRIVATE_KEY = Get-Content $Key -Raw
  $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = ""
} else {
  Write-Warning "No update signing key at $Key: building without in-app updates."
}
npm run build -w "@cos/desktop" -- --config $OverridePath
Remove-Item $OverridePath -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "Installers:"
Get-ChildItem -Recurse "apps\desktop\src-tauri\target\release\bundle" -Include *.exe, *.msi, *.sig | ForEach-Object { $_.FullName }
Write-Host "Copy the bundle\nsis and bundle\msi folders to the Linux PC, then run:"
Write-Host "  scripts/deploy.sh release --version <version> --from <copied folder>"
