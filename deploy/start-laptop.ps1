<#
  Start the Centralized Trading Engine on this laptop.

  In plain words:
    This script downloads the engine's code from GitHub at ONE fixed version, makes a
    private Python corner for it (a "virtual environment"), installs what it needs,
    starts the engine on this computer only (127.0.0.1) and opens the dashboard.
    Nothing is installed system-wide. No key is asked for. Practice money only.

  It is not automatic: you download it, right-click > "Run with PowerShell" (or run it
  in a PowerShell window), and Windows may ask you to confirm. Python 3.10 or newer
  must already be on the laptop (python.org).

  Stop the engine: press Ctrl+C in this window, or close the window.
#>
param(
  [string]$Ref  = "__REF__",                                  # the exact version (a git commit) to run
  [string]$Repo = "sudhanshubb/centralized-trading-engine",
  [string]$Page = "https://bhargavs-projects.web.app/cte/app/",
  [int]$Port    = 8000,
  [switch]$ReplayOnly,                                        # recorded MOCK data only; no internet after the download
  [switch]$NoBrowser                                          # do not open the dashboard (used when testing)
)
$ErrorActionPreference = "Stop"
Write-Host "`n  Centralized Trading Engine - laptop start`n  code: github.com/$Repo @ $Ref`n"

# 1. Python
$py = $null
foreach ($c in @(@("py","-3"), @("python"), @("python3"))) {
  try { $v = & $c[0] $c[1..9] -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]"3.10") { $py = $c; break } } catch {}
}
if (-not $py) { Write-Host "Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and run this again."; exit 1 }

# 2. Code at the fixed version (kept under your user folder; delete the folder to remove everything)
$home_ = Join-Path $env:LOCALAPPDATA "cte-engine"
$dir   = Join-Path $home_ $Ref
if (-not (Test-Path (Join-Path $dir "run.py"))) {
  New-Item -ItemType Directory -Force -Path $home_ | Out-Null
  $zip = Join-Path $home_ "$Ref.zip"
  Write-Host "Downloading the code ..."
  [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
  Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/$Repo/archive/$Ref.zip" -OutFile $zip
  Write-Host ("  SHA-256 of the download: " + (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower())
  $tmp = Join-Path $home_ "unzip-$Ref"
  if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
  Expand-Archive -Path $zip -DestinationPath $tmp
  Move-Item -Path (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName -Destination $dir
  Remove-Item -Recurse -Force $tmp; Remove-Item -Force $zip
}

# 3. A private Python corner, and what the engine needs
$venv = Join-Path $dir ".venv"
$vpy  = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $vpy)) {
  Write-Host "Preparing Python (first run only, about a minute) ..."
  & $py[0] $py[1..9] -m venv $venv
  & $vpy -m pip install --quiet --disable-pip-version-check -r (Join-Path $dir "requirements.txt")
}

# 4. Start: this computer only, and only the dashboard page may call it
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
  Write-Host "Port $Port is already in use. If the engine is already running, just open: $Page`?api=http://localhost:$Port"; exit 1
}
$env:CTE_CORS_ORIGINS = ([uri]$Page).GetLeftPart([UriPartial]::Authority) + ",http://localhost:$Port,http://127.0.0.1:$Port"
$run = @("run.py")
if (-not $ReplayOnly) { $run += "--auto" }                 # --auto: live Testnet prices, falls back to the recording by itself
$run += @("--port", "$Port")
if (-not $NoBrowser) { Start-Job -ScriptBlock { param($u) Start-Sleep -Seconds 6; Start-Process $u } -ArgumentList "$Page`?api=http://localhost:$Port" | Out-Null }
Write-Host "Starting the engine on http://127.0.0.1:$Port  (Ctrl+C stops it). Dashboard: $Page`?api=http://localhost:$Port`n"
Set-Location $dir
& $vpy $run
