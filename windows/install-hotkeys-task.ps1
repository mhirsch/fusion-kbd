<#
.SYNOPSIS
    Register (or remove) the fusionkbd hotkey daemon as a logon task.

.DESCRIPTION
    Creates a Scheduled Task that starts the daemon when you log on, running as
    you, in your session. Not a Windows service: services live in session 0 and
    cannot see your keystrokes or draw the OSD.

    Uses pythonw.exe so no console window appears.

.EXAMPLE
    .\install-hotkeys-task.ps1
    .\install-hotkeys-task.ps1 -Arguments "--watch-fn-space --grab-f-keys"
    .\install-hotkeys-task.ps1 -Uninstall
#>

[CmdletBinding(SupportsShouldProcess)]
param(
    [switch]$Uninstall,
    [string]$TaskName = 'FusionKbd Hotkeys',
    [string]$ScriptPath = (Join-Path $PSScriptRoot 'fusionkbd_daemon.py'),
    [string]$Arguments = '--watch-fn-space --restore',
    [string]$Pythonw = ''
)

$ErrorActionPreference = 'Stop'

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        if ($PSCmdlet.ShouldProcess($TaskName, 'Unregister')) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host "  removed '$TaskName'"
        }
    } else {
        Write-Host "  '$TaskName' is not registered."
    }
    Write-Host '  (a running daemon keeps going until you press ctrl+alt+shift+F12)'
    return
}

if (-not (Test-Path $ScriptPath)) { throw "Not found: $ScriptPath" }

if (-not $Pythonw) {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $python) { throw 'python not on PATH; pass -Pythonw explicitly.' }
    $Pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
}
if (-not (Test-Path $Pythonw)) { throw "pythonw not found at $Pythonw" }

Write-Host "  interpreter : $Pythonw"
Write-Host "  script      : $ScriptPath"
Write-Host "  arguments   : $Arguments"

$action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument ("`"$ScriptPath`" $Arguments") `
    -WorkingDirectory (Split-Path $ScriptPath)

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

# Interactive, in the user's own session. Highest privileges are not needed -
# brightness and HID access both work as a standard user.
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited

# Defaults that make sense for a laptop: keep running on battery, no timeout,
# and restart if it dies.
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -DontStopOnIdleEnd `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

if ($PSCmdlet.ShouldProcess($TaskName, 'Register logon task')) {
    Register-ScheduledTask -TaskName $TaskName -Action $action `
        -Trigger $trigger -Principal $principal -Settings $settings `
        -Description 'Keyboard and screen brightness hotkeys for Gigabyte AERO' `
        -Force | Out-Null
    Write-Host "`n  registered '$TaskName' (starts at logon)"
}

Write-Host ''
Write-Host '  start it now:   Start-ScheduledTask -TaskName ''' -NoNewline
Write-Host "$TaskName'"
Write-Host '  check state:    Get-ScheduledTask -TaskName ''' -NoNewline
Write-Host "$TaskName' | Select State, LastTaskResult"
Write-Host '  stop the app:   ctrl+alt+shift+F12'
Write-Host ''
Write-Host '  If it does not appear to start, run the daemon once from a normal'
Write-Host '  console first - errors go to stderr and pythonw discards them.'
