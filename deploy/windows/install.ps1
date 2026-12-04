<#
 First-time setup on a Windows server. Run from anywhere:   powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
 This only installs the app itself (api, worker, beat) — it does not run or
 install a reverse proxy. Put this server's existing reverse proxy (IIS, nginx,
 whatever already fronts every other app here) in front of 127.0.0.1:$env:CI_PORT
 (default 8444). See deploy\windows\README.md's "Reverse proxy" section.
#>
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$backend = Join-Path $root "backend"
$venv = Join-Path $backend ".venv"

function Need($cmd, $hint) { if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { Write-Warning "Missing '$cmd'. $hint"; $script:missing = $true } }
$missing = $false
Need "node"   "winget install OpenJS.NodeJS.LTS"
Need "pm2"    "npm install -g pm2"
Need "ffmpeg" "winget install Gyan.FFmpeg (needed for recording transcription)"
if ($missing) { Write-Warning "Install the tools above (then open a NEW terminal so PATH updates) and re-run." }

if (-not (Test-Path "$venv\Scripts\python.exe")) {
  $py = $null
  foreach ($v in "3.13", "3.12") { & py "-$v" --version 2>$null; if ($LASTEXITCODE -eq 0) { $py = @("py", "-$v"); break } }
  if (-not $py) { throw "Python 3.12 or 3.13 is required (winget install Python.Python.3.13). Python 3.14+ can't install the pinned dependencies." }
  Write-Host "Creating virtual environment with $($py -join ' ')..."
  & $py[0] $py[1] -m venv $venv
}
Write-Host "Installing pinned dependencies..."
& "$venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
& "$venv\Scripts\python.exe" -m pip install --quiet -r (Join-Path $backend "requirements.lock.txt")
& "$venv\Scripts\python.exe" -m pip check

$envFile = Join-Path $backend ".env"
if (-not (Test-Path $envFile)) {
  Copy-Item (Join-Path $PSScriptRoot ".env.example") $envFile
  Write-Host "Created $envFile - fill it in before starting."
}
icacls $envFile /inheritance:r /grant:r "Administrators:F" "SYSTEM:F" "${env:USERNAME}:F" | Out-Null
Write-Host "Restricted $envFile to Administrators, SYSTEM and $env:USERNAME."

Write-Host @"

Next:
  1. Edit $envFile
  2. cd $backend
     .venv\Scripts\python -m app.cli check-config
     .venv\Scripts\python -m app.cli bootstrap --admin-email <admin@yourdomain>
  3. pm2 start $PSScriptRoot\ecosystem.config.cjs ; pm2 save
  4. Point your reverse proxy at 127.0.0.1:`$env:CI_PORT (default 8444) — see
     deploy\windows\README.md's "Reverse proxy" section and iis-web.config.example.
     Keep port 8444 and Redis closed to the network; only the proxy's 80/443
     need to be reachable, and those are almost certainly open already.
"@
