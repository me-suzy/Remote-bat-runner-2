# Opens the Claude Windows app for the currently logged-in user.
# If Claude already has a window, try to bring it to the foreground instead
# of starting a second instance.
$ErrorActionPreference = 'Stop'

$startApp = Get-StartApps | Where-Object { $_.Name -eq 'Claude' } | Select-Object -First 1
$package = if ($startApp) { Get-AppxPackage | Where-Object { $startApp.AppID.StartsWith($_.PackageFamilyName + '!') } | Select-Object -First 1 }
$mutex = New-Object System.Threading.Mutex($false, 'Local\RemoteBatRunner-OpenClaude')
if (-not $mutex.WaitOne(0)) { Write-Output 'Claude launch is already in progress.'; exit 0 }
try {
function Try-ActivateClaude {
    $candidates = Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ProcessName -eq 'claude' -or ($package -and $_.Path -and $_.Path.StartsWith($package.InstallLocation + '\', [StringComparison]::OrdinalIgnoreCase))
    }

    foreach ($p in $candidates) {
        if ($p.MainWindowHandle -ne 0 -and $p.MainWindowTitle) {
            try {
                $wshell = New-Object -ComObject WScript.Shell
                if ($wshell.AppActivate($p.Id)) {
                    return $true
                }
            } catch { }
        }
    }
    return $false
}

if (Try-ActivateClaude) {
    Write-Output 'Claude is already open; activated its window.'
    exit 0
}

# An existing Win32 process without an activatable window must not be duplicated.
if (Get-Process -Name claude -ErrorAction SilentlyContinue) {
    Write-Output 'Claude is running; Windows did not allow foreground activation.'
    exit 0
}

# Microsoft Store / packaged app: resolve the installed AppUserModelID dynamically.
if (-not $startApp) {
    $startApp = Get-StartApps | Where-Object { $_.Name -match 'Claude' } | Select-Object -First 1
}
if ($startApp) {
    Start-Process -WindowStyle Hidden explorer.exe "shell:AppsFolder\$($startApp.AppID)"
    Start-Sleep -Seconds 2
    Try-ActivateClaude | Out-Null
    Write-Output "Started Claude via AppUserModelID: $($startApp.AppID)"
    exit 0
}

# Win32 fallback locations used by the Claude desktop installer.
$possible = @(
    "$env:LOCALAPPDATA\AnthropicClaude\claude.exe",
    "$env:LOCALAPPDATA\Programs\Claude\Claude.exe",
    "$env:ProgramFiles\Claude\Claude.exe",
    "${env:ProgramFiles(x86)}\Claude\Claude.exe"
) | Where-Object { $_ -and (Test-Path $_) }

if ($possible.Count -gt 0) {
    Start-Process -WindowStyle Hidden $possible[0]
    Write-Output "Started Claude: $($possible[0])"
    exit 0
}

# The installer keeps versioned folders, so fall back to the newest executable.
$found = Get-ChildItem "$env:LOCALAPPDATA\AnthropicClaude" -Filter claude.exe -Recurse -ErrorAction SilentlyContinue |
         Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($found) {
    Start-Process -WindowStyle Hidden $found.FullName
    Write-Output "Started Claude: $($found.FullName)"
    exit 0
}

throw 'Claude could not be found. Open it once manually, then run this script again.'

} finally { $mutex.ReleaseMutex(); $mutex.Dispose() }
