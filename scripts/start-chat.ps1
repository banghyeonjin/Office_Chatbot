param([switch]$OpenBrowser, [switch]$OpenWhenReady, [int]$LauncherId)

$ErrorActionPreference = 'Stop'
$chatUrl = 'http://127.0.0.1:5173'

function Open-OfficeChatPage {
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($LauncherId -and -not (Get-Process -Id $LauncherId -ErrorAction SilentlyContinue)) { return }
        try {
            $health = Invoke-RestMethod -Uri "$chatUrl/api/health" -TimeoutSec 2 -MaximumRedirection 0
            if ($health.status -eq 'ok') {
                Start-Process -FilePath $chatUrl
                return
            }
        } catch {
            # Vite can accept requests before the API is ready.
        }
        Start-Sleep -Milliseconds 600
    }
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show(
        "채팅 화면을 열지 못했습니다. Office Chatbot 실행 창의 오류를 확인하세요.`n$chatUrl",
        'Office Chatbot', 'OK', 'Warning')
}

if ($OpenWhenReady) {
    Open-OfficeChatPage
    exit 0
}

$project = Split-Path -Parent $PSScriptRoot
$python = (Resolve-Path -LiteralPath "$project\.venv\Scripts\python.exe").Path
$frontend = Join-Path $project 'frontend'
$listeners = Get-NetTCPConnection -State Listen
$backend = $listeners | Where-Object LocalPort -eq 8000 | Select-Object -First 1
$vite = $listeners | Where-Object LocalPort -eq 5173 | Select-Object -First 1

if ($vite) {
    $existingWeb = Get-CimInstance Win32_Process -Filter "ProcessId=$($vite.OwningProcess)"
    if ($existingWeb.CommandLine -notmatch 'vite[\\/]bin[\\/]vite\.js') {
        throw 'Port 5173 is in use by another application.'
    }
} else {
    $node = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty Source
    if (-not $node) {
        $runtime = Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' |
            Sort-Object Version -Descending | Select-Object -First 1
        if (-not $runtime) { throw 'Install Node.js to start the frontend.' }
        $node = Join-Path $runtime.InstallLocation 'dependencies\node\bin\node.exe'
    }
    $node = (Resolve-Path -LiteralPath $node).Path
    $viteEntry = (Resolve-Path -LiteralPath "$frontend\node_modules\vite\bin\vite.js").Path
}

if ($backend) {
    $server = Get-CimInstance Win32_Process -Filter "ProcessId=$($backend.OwningProcess)"
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($server.ParentProcessId)"
    $ownsServer = $server.ExecutablePath -eq $python -or $parent.ExecutablePath -eq $python -or
        $server.CommandLine -match [regex]::Escape($python)
    $singleServer = $ownsServer -and $server.CommandLine -match 'uvicorn app\.main:app' -and
        $server.CommandLine -notmatch '--reload'
    if ($singleServer -and $OpenBrowser) {
        Add-Type -AssemblyName System.Windows.Forms
        $choice = [System.Windows.Forms.MessageBox]::Show(
            "기존 API 서버를 다시 시작해 최신 코드를 적용할까요?`n`n예  ·  재시작합니다. 작성 중인 내용과 대기 중인 승인이 사라질 수 있습니다.`n아니요  ·  현재 서버를 유지하고 채팅 화면만 엽니다.",
            'Office Chatbot', 'YesNoCancel', 'Question', 'Button2')
        if ($choice -eq 'Cancel') { exit 0 }
        if ($choice -eq 'Yes') {
            Stop-Process -Id $server.ProcessId -ErrorAction Stop
            Wait-Process -Id $server.ProcessId -Timeout 5 -ErrorAction SilentlyContinue
            $backend = $null
        }
    }
    if ($backend) {
        try {
            $spec = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/openapi.json' -TimeoutSec 5 -MaximumRedirection 0
        } catch {
            throw '8000번 포트에서 Office Chatbot 서버를 확인할 수 없습니다. 기존 실행 창을 확인하세요.'
        }
        if ($spec.info.title -ne 'Office Chatbot' -or -not $spec.paths.'/api/requests') {
            throw '다른 프로그램이 8000번 포트를 사용 중입니다.'
        }
        if (-not $spec.paths.'/api/expense/workspace') {
            $warning = '현재 서버에 지출결의 기능이 없습니다. 작업을 저장한 뒤 기존 Office Chatbot 실행 창에서 Ctrl+C로 종료하고 start-chat.cmd를 다시 실행하세요.'
            Write-Warning $warning
            if ($OpenBrowser) {
                Add-Type -AssemblyName System.Windows.Forms
                [void][System.Windows.Forms.MessageBox]::Show($warning, 'Office Chatbot', 'OK', 'Warning')
            }
        }
    }
}

Push-Location $project
$webProcess = $null
$dbProcess = $null
try {
    $chroma = Join-Path $project '.tools\chroma\chroma.exe'
    if ((Test-Path -LiteralPath $chroma) -and -not ($listeners | Where-Object LocalPort -eq 8001)) {
        $useLocal = & $python -c "from backend.app.config import CHROMA_URL; print(int(CHROMA_URL in ('http://127.0.0.1:8001', 'http://localhost:8001')))"
        if ($useLocal -eq '1') {
            $dbProcess = Start-Process -FilePath $chroma -WorkingDirectory $project -WindowStyle Hidden `
                -ArgumentList 'run --host 127.0.0.1 --port 8001 --path .\data\chroma' -PassThru `
                -RedirectStandardError "$env:TEMP\office-chatbot-chroma.err.log"
        }
    }
    if (-not $vite) {
        $options = @{
            FilePath = $node
            WorkingDirectory = $frontend
            WindowStyle = 'Hidden'
            ArgumentList = '"' + $viteEntry + '"'
            RedirectStandardError = "$env:TEMP\office-chatbot-vite.err.log"
        }
        $webProcess = Start-Process @options -PassThru
    }
    Write-Host 'Office Chatbot: http://127.0.0.1:5173'
    if ($backend) {
        if ($OpenBrowser) { Open-OfficeChatPage }
        # Keep only services launched by this window alive while the API is running.
        if ($webProcess -or $dbProcess) {
            Write-Host '실행 중에는 이 창을 열어 두세요. 종료하려면 Ctrl+C를 누르세요.'
            Wait-Process -Id $backend.OwningProcess -ErrorAction SilentlyContinue
        }
        exit 0
    }
    Write-Host '서버가 준비되면 채팅 화면이 열립니다. 사용 중에는 이 창을 열어 두세요. 종료하려면 Ctrl+C를 누르세요.'
    if ($OpenBrowser) {
        $arguments = '-NoProfile -ExecutionPolicy RemoteSigned -File "' + $PSCommandPath + '" -OpenWhenReady -LauncherId ' + $PID
        Start-Process -FilePath "$PSHOME\powershell.exe" -ArgumentList $arguments -WindowStyle Hidden -WorkingDirectory $project
    }
    & $python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload --reload-dir backend
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    if ($webProcess -and -not $webProcess.HasExited) {
        Stop-Process -InputObject $webProcess
    }
    if ($dbProcess -and -not $dbProcess.HasExited) {
        Stop-Process -InputObject $dbProcess
    }
    Pop-Location
}
