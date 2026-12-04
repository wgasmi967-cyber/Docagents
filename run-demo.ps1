param(
    [string]$BindHost = '',
    [ValidateRange(0, 65535)][int]$Port = 0,
    [switch]$Stop
)
$ErrorActionPreference = 'Stop'
$serviceRoot = $PSScriptRoot
$python = Join-Path $serviceRoot '.venv\Scripts\python.exe'
$logRoot = Join-Path $serviceRoot 'storage\demo-logs'
$recordFile = Join-Path $logRoot 'processes.json'
if (-not (Test-Path -LiteralPath $python)) { throw 'Environnement absent. Exécutez uv sync --locked dans ce dossier.' }
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null

function Get-ProcessInfo([int]$ProcessId) {
    Get-CimInstance Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
}
function Test-ServiceProcess($Process) {
    if (-not $Process) { return $false }
    if ($Process.ExecutablePath -eq $python -or ([string]$Process.CommandLine).Contains($python)) { return $true }
    $parent = Get-ProcessInfo $Process.ParentProcessId
    return $parent -and ($parent.ExecutablePath -eq $python -or ([string]$parent.CommandLine).Contains($python))
}
function Save-Process($Process) {
    $info = Get-ProcessInfo $Process.Id
    if (-not $info) { throw 'Le processus a quitté au démarrage. Consultez storage/demo-logs.' }
    return @{ id = $info.ProcessId; created = $info.CreationDate.ToUniversalTime().ToString('o') }
}
function Stop-Recorded($Entry) {
    if (-not $Entry) { return }
    $info = Get-ProcessInfo $Entry.id
    if ($info -and (Test-ServiceProcess $info) -and $info.CreationDate.ToUniversalTime().ToString('o') -eq $Entry.created) {
        # Only a process launched and recorded by this service; includes its venv launcher child.
        & taskkill.exe /PID $info.ProcessId /T /F | Out-Null
    }
}

# An exclusive file handle prevents simultaneous launchers from spawning duplicate workers.
$launchLock = [IO.File]::Open((Join-Path $logRoot 'launcher.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
$previousHost = $env:API_HOST
$previousPort = $env:API_PORT
$threadNames = @('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'TOKENIZERS_PARALLELISM')
$previousThreads = @{}
foreach ($name in $threadNames) { $previousThreads[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
$owned = @{}
try {
    if (Test-Path -LiteralPath $recordFile) {
        $saved = Get-Content -LiteralPath $recordFile -Raw | ConvertFrom-Json
        if ($saved.root -eq $serviceRoot) {
            foreach ($name in @('api', 'worker')) {
                $entry = $saved.$name
                if ($entry) { $owned[$name] = $entry }
            }
        }
    }
    if ($Stop) {
        Stop-Recorded $owned.worker
        Stop-Recorded $owned.api
        Write-Host 'Processus lancés par ce démonstrateur arrêtés. Les autres processus sont conservés.'
        return
    }
    if (-not (Test-Path -LiteralPath (Join-Path $serviceRoot '.env'))) {
        Copy-Item -LiteralPath (Join-Path $serviceRoot '.env.example') -Destination (Join-Path $serviceRoot '.env')
        Write-Warning 'Fichier .env créé. Renseignez GROQ_API_KEY et TAVILY_API_KEY pour les fonctions IA.'
    }
    $configText = & $python -c "import json; from docagent.core.config import settings; c=settings(); print(json.dumps({'host':c.api_host,'port':c.api_port}))"
    if ($LASTEXITCODE -ne 0) { throw 'Configuration invalide. Vérifiez .env.' }
    $config = $configText | ConvertFrom-Json
    if (-not $BindHost) { $BindHost = $config.host }
    if ($Port -eq 0) { $Port = $config.port }
    $env:API_HOST = $BindHost
    $env:API_PORT = [string]$Port
    # Bound CPU thread pools for the local E5 model on memory-constrained laptops.
    $env:OPENBLAS_NUM_THREADS = '1'
    $env:OMP_NUM_THREADS = '1'
    $env:MKL_NUM_THREADS = '1'
    $env:TOKENIZERS_PARALLELISM = 'false'
    $browserHost = if ($BindHost -in @('0.0.0.0', '::')) { '127.0.0.1' } else { $BindHost }
    if ($browserHost.Contains(':')) { $browserHost = "[$browserHost]" }
    $baseUrl = "http://${browserHost}:$Port"
    $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($listener) {
        if (-not (Test-ServiceProcess (Get-ProcessInfo $listener.OwningProcess))) {
            throw "Le port $Port appartient à une autre application. Choisissez -Port 8001, par exemple."
        }
        Write-Host 'API DocAgent existante réutilisée.'
    } else {
        $api = Start-Process -FilePath $python -ArgumentList @('-m', 'docagent.cli', 'serve') -WorkingDirectory $serviceRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot 'api.log') -RedirectStandardError (Join-Path $logRoot 'api-error.log')
        $owned.api = Save-Process $api
    }
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try {
            $health = Invoke-RestMethod "$baseUrl/api/docagent/v1/health/ready" -TimeoutSec 2
            if ($health.status -eq 'ready') { $ready = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 300
    }
    if (-not $ready) { throw 'API indisponible au démarrage. Consultez storage/demo-logs/api-error.log.' }
    $demoPage = Invoke-WebRequest "$baseUrl/demo/" -UseBasicParsing -TimeoutSec 5
    if ($demoPage.Content -notmatch 'Intelligent Curator Studio') {
        throw 'Le serveur existant ne charge pas cette interface. Redemarrez API DocAgent apres sa mise a jour.'
    }
    $workers = @(Get-CimInstance Win32_Process | Where-Object {
        $_.CommandLine -match '-m\s+docagent\.worker(?:\s|$)' -and (Test-ServiceProcess $_)
    })
    if ($workers.Count -eq 0) {
        $worker = Start-Process -FilePath $python -ArgumentList @('-m', 'docagent.worker') -WorkingDirectory $serviceRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logRoot 'worker.log') -RedirectStandardError (Join-Path $logRoot 'worker-error.log')
        $owned.worker = Save-Process $worker
    } else { Write-Host 'Worker DocAgent existant réutilisé ; aucun worker supplémentaire lancé.' }
    @{ root = $serviceRoot; api = $owned.api; worker = $owned.worker } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $recordFile -Encoding UTF8
    Write-Host "DocAgent : $baseUrl/demo/"
    Write-Host 'Journaux : storage/demo-logs (worker-error.log contient aussi les phases de traitement).'
    Write-Host 'Arrêt des processus lancés ici : .\run-demo.ps1 -Stop'
    Write-Host 'La disponibilité de lAPI ne garantit pas le chargement du modèle ni les quotas des fournisseurs.'
} catch {
    # Record newly started processes even if startup fails, so -Stop can clean up safely.
    @{ root = $serviceRoot; api = $owned.api; worker = $owned.worker } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $recordFile -Encoding UTF8
    throw
} finally {
    $env:API_HOST = $previousHost
    $env:API_PORT = $previousPort
    foreach ($name in $threadNames) { [Environment]::SetEnvironmentVariable($name, $previousThreads[$name], 'Process') }
    $launchLock.Dispose()
}
