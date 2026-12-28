# Installerar winget-rapporten pa den har datorn: egen SSH-nyckel och en daglig schemalagd uppgift.
# Skriver ut raden som ska laggas in i serverns ~/.ssh/authorized_keys. Ror inte servern sjalv.
param(
    [string]$HostName = $env:COMPUTERNAME.ToLower(),
    [string]$At = "07:05"
)
$ErrorActionPreference = "Stop"

if ($HostName -notmatch '^[a-z0-9_-]{1,40}$') { throw "Ogiltigt datornamn: $HostName" }

$folder = Join-Path $env:USERPROFILE ".clio\winget-report"
New-Item -ItemType Directory -Force $folder | Out-Null
Copy-Item (Join-Path $PSScriptRoot "winget-report.ps1") $folder -Force

$keyFile = Join-Path $env:USERPROFILE ".ssh\clio_winget_report"
if (-not (Test-Path $keyFile)) {
    New-Item -ItemType Directory -Force (Split-Path $keyFile) | Out-Null
    # Utan losenfras: nyckeln kan bara lamna en rapport (tvingat kommando pa servern).
    # PowerShell 5.1 och 7 skickar en tom losenfras olika till externa program.
    $empty = if ($PSVersionTable.PSVersion.Major -ge 7) { '' } else { '""' }
    ssh-keygen -q -t ed25519 -N $empty -C "winget-report $HostName" -f $keyFile
}

$script = Join-Path $folder "winget-report.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Clio winget-rapport" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null

$command = "/home/clioadmin/19.0/clio-tools/.venv/bin/python /home/clioadmin/19.0/clio-tools/clio-versionwatch/winget_receive.py $HostName"
""
"Lagg till denna rad i ~/.ssh/authorized_keys for clioadmin pa EliteDesk:"
""
"command=`"$command`",restrict $(Get-Content "$keyFile.pub")"
