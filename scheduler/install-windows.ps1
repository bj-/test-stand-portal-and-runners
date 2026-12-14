#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string]$Config,
    [Parameter(Mandatory)] [string]$Python,
    [ValidateSet('User', 'Service')] [string]$Mode = 'User',
    [PSCredential]$Credential
)
$ErrorActionPreference = 'Stop'
$name = 'TestPortalScheduler'
$configPath = (Get-Item -LiteralPath $Config).FullName
$exe = (Get-Item -LiteralPath $Python).FullName
$worker = Join-Path $PSScriptRoot 'worker.py'
if ((Get-Service -Name $name -ErrorAction SilentlyContinue) -or
    (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue)) {
    throw "Already installed: $name"
}
& $exe -B -c "import sys,zoneinfo; assert sys.version_info >= (3,12); zoneinfo.ZoneInfo('Europe/Moscow')"
if ($LASTEXITCODE) { throw 'Python 3.12+ and tzdata required' }
if ($Mode -eq 'Service') {
    if (-not $Credential) { throw 'Provide a dedicated service identity with -Credential' }
    $launcher = Join-Path $PSScriptRoot 'service_windows.py'
    $command = '"{0}" -B "{1}" "{2}"' -f $exe, $launcher, $configPath
    New-Service -Name $name -BinaryPathName $command -Credential $Credential -StartupType Automatic
    Start-Service -Name $name
} else {
    $pythonw = (Get-Item -LiteralPath (Join-Path (Split-Path $exe) 'pythonw.exe')).FullName
    $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument ('-B "{0}" --config "{1}"' -f $worker, $configPath) -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 1)
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Trigger $trigger -Settings $settings
    Start-ScheduledTask -TaskName $name
}
