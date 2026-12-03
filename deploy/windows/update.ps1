<# Pull the latest code, refresh dependencies and restart:   powershell -ExecutionPolicy Bypass -File deploy\windows\update.ps1 #>
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
git -C $root pull --ff-only
& "$root\backend\.venv\Scripts\python.exe" -m pip install --quiet -r "$root\backend\requirements.lock.txt"
pm2 restart "$PSScriptRoot\ecosystem.config.cjs"
pm2 save
Start-Sleep -Seconds 5
try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8444/api/v1/health).Content } catch { Write-Warning "Health check failed: pm2 logs ci-api" }
