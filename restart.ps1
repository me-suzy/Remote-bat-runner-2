# Updates the runner from GitHub and restarts it cleanly.
# Run it with restart.bat, or: powershell -ExecutionPolicy Bypass -File restart.ps1
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot

$port = 5000
$cfg = Join-Path $PSScriptRoot "config.py"
if (Test-Path -LiteralPath $cfg) {
    $hit = Select-String -Path $cfg -Pattern '^\s*PORT\s*=\s*(\d+)' | Select-Object -First 1
    if ($hit) { $port = [int]$hit.Matches[0].Groups[1].Value }
}

function Test-Server {
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:$port/health" -UseBasicParsing -TimeoutSec 5
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

function Wait-Server([int]$seconds) {
    $tries = [math]::Ceiling($seconds / 5)
    for ($i = 1; $i -le $tries; $i++) {
        if (Test-Server) { return $true }
        Start-Sleep -Seconds 5
    }
    return $false
}

Write-Host ""
Write-Host "1/5  Aduc modificarile de pe GitHub" -ForegroundColor Cyan
git pull origin main

Write-Host ""
Write-Host "2/5  Opresc serverul" -ForegroundColor Cyan
$running = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
             Where-Object { $_.CommandLine -like '*app.py*' })
if ($running.Count -eq 0) {
    Write-Host "     nu rula niciunul"
} else {
    foreach ($proc in $running) {
        Write-Host "     opresc PID $($proc.ProcessId)"
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

Write-Host ""
Write-Host "3/5  Opresc tunelul ngrok" -ForegroundColor Cyan
Stop-Process -Name ngrok -Force -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "4/5  Astept ca ngrok sa elibereze domeniul" -ForegroundColor Cyan
Write-Host "     Contul gratuit permite o singura sesiune, iar cea veche"
Write-Host "     expira abia dupa aproape un minut. Fara pauza asta,"
Write-Host "     pornirea este refuzata si serverul moare imediat."
for ($s = 60; $s -ge 1; $s--) {
    Write-Host -NoNewline ("`r     mai sunt {0,2} secunde " -f $s)
    Start-Sleep -Seconds 1
}
Write-Host "`r     gata                    "

Write-Host ""
Write-Host "5/5  Pornesc din nou" -ForegroundColor Cyan
Start-ScheduledTask -TaskName 'RemoteBatRunner-AtLogon' -ErrorAction SilentlyContinue

if (Wait-Server 45) {
    Write-Host "     pornit prin task-ul programat" -ForegroundColor Green
} else {
    Write-Host "     task-ul nu l-a pornit, incerc direct" -ForegroundColor Yellow
    $python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if ($python) {
        Start-Process -FilePath $python -ArgumentList "app.py" -WorkingDirectory $PSScriptRoot
    } else {
        Write-Host "     python.exe nu e in PATH" -ForegroundColor Yellow
    }
    if (-not (Wait-Server 45)) {
        Write-Host ""
        Write-Host "NU A PORNIT." -ForegroundColor Red
        Write-Host "Ruleaza .\start.bat ca sa vezi eroarea pe ecran." -ForegroundColor Red
        Write-Host ""
        Read-Host "Enter pentru iesire"
        exit 1
    }
    Write-Host "     pornit direct" -ForegroundColor Green
}

Write-Host ""
Write-Host "SERVERUL RASPUNDE" -ForegroundColor Green
$urls = Join-Path $PSScriptRoot "current_url.txt"
if (Test-Path -LiteralPath $urls) {
    Write-Host ""
    Write-Host "Linkurile tale private:" -ForegroundColor Cyan
    Get-Content -LiteralPath $urls | ForEach-Object { if ($_) { Write-Host "  $_" } }
}
Write-Host ""
Read-Host "Enter pentru iesire"
