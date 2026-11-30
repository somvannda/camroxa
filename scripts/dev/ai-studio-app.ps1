# Launch the built AI Studio desktop app.
#
# UI-only preview (no backend calls):
#   pwsh -File scripts/dev/ai-studio-app.ps1 -DevUI -SkipApi
#
# Local backend + sign-in:
#   pwsh -File scripts/dev/ai-studio-app.ps1
#
# The backend needs provider keys (key pool) and PLATFORM_ENCRYPTION_MASTER_KEY
# for real AI generation; the script only starts the API and points the app at it.
param(
    [switch]$DevUI,
    [switch]$SkipApi,
    [int]$ApiPort = 8100,
    [string]$ApiHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$desktop = Join-Path $root "desktop-electron"
$electron = Join-Path $desktop "node_modules\electron\dist\electron.exe"
$entry = Join-Path $desktop "dist-electron\main.cjs"

if (-not (Test-Path $electron)) {
    throw "Electron is not installed. Run: cd desktop-electron; npm install"
}
if (-not (Test-Path $entry)) {
    throw "Desktop bundle is missing. Run: cd desktop-electron; npm run build; npm run vizzy:build"
}
if (-not (Test-Path (Join-Path $desktop "vizzy-dist\index.html"))) {
    throw "Vizzy bundle is missing. Run: cd desktop-electron; npm run vizzy:build"
}

$apiProcess = $null
if (-not $SkipApi) {
    $healthUrl = "http://${ApiHost}:${ApiPort}/health"
    $healthy = $false
    try {
        $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 $healthUrl
        $healthy = $response.StatusCode -eq 200
    } catch {
        $healthy = $false
    }

    if (-not $healthy) {
        Write-Host "Starting platform_api on ${ApiHost}:${ApiPort} ..."
        $apiProcess = Start-Process -FilePath "python" `
            -ArgumentList "-m", "uvicorn", "platform_api.main:app", "--host", $ApiHost, "--port", "$ApiPort" `
            -WorkingDirectory $root -PassThru -WindowStyle Hidden
    } else {
        Write-Host "platform_api already running on ${ApiHost}:${ApiPort}."
    }

    $deadline = (Get-Date).AddSeconds(45)
    do {
        Start-Sleep -Milliseconds 750
        try {
            $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 $healthUrl
            if ($response.StatusCode -eq 200) { break }
        } catch {
            if ($apiProcess -and $apiProcess.HasExited) {
                throw "platform_api exited during startup. Run it manually to see the error."
            }
        }
    } while ((Get-Date) -lt $deadline)

    if ((Get-Date) -ge $deadline) {
        throw "platform_api did not become healthy at $healthUrl."
    }
    Write-Host "platform_api is healthy."
    if ($response.Content -match '"fal":false' -or $response.Content -match '"deepseek":false') {
        Write-Warning "Provider services report unavailable. Real AI generation will fail until keys are configured."
    }
}

$env:CAMXORA_API_BASE_URL = "http://${ApiHost}:${ApiPort}/api/v1"
if ($DevUI) {
    $env:CAMXORA_DEV_AUTH = "1"
    Write-Host "Dev UI mode: the sign-in gate is bypassed; AI calls will be unauthenticated."
} else {
    Remove-Item Env:CAMXORA_DEV_AUTH -ErrorAction SilentlyContinue
    Write-Host "Sign in with a local platform account."
}

Push-Location $desktop
try {
    & $electron $entry
} finally {
    Pop-Location
    if ($apiProcess -and -not $apiProcess.HasExited) {
        Write-Host "Stopping platform_api (pid $($apiProcess.Id))..."
        Stop-Process -Id $apiProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
