<#
.SYNOPSIS
  Läser upp (unseal) EliteDesk: lägger servicekontons lösenord i serverns minne efter omstart/strömavbrott.

.DESCRIPTION
  Huvudposterna ligger i lösenordsvalvet (RoboForm, mapp "Clio servicekonton").
  Skriptet frågar efter varje hemlighet som saknas på servern (dold inmatning) och skickar den över SSH
  som base64 på stdin till /run/clio-secrets/<namn> (tmpfs, chmod 600). Värdet hamnar aldrig i kommandorad,
  shell-historik, logg eller på disk, och skrivs aldrig ut.
  Vilka namn som finns styrs av clio-tools/clio-core/secrets.list på servern (bara namn, aldrig värden).

.PARAMETER All
  Fråga efter alla hemligheter, även de som redan finns (rotation av lösenord).
.PARAMETER Server
  SSH-mål. Vid ProtonVPN: clioadmin@192.168.1.187.
#>
[CmdletBinding()]
param(
    [string]$Server = "clioadmin@100.107.127.104",
    [switch]$All
)
$ErrorActionPreference = "Stop"
$sshOpts = @("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
$dir = "/run/clio-secrets"

function Invoke-Remote([string]$cmd) {
    $out = & ssh @sshOpts $Server $cmd
    if ($LASTEXITCODE -ne 0) { throw "ssh misslyckades ($LASTEXITCODE): $cmd" }
    return $out
}

$names = @(Invoke-Remote "cat ~/19.0/clio-tools/clio-core/secrets.list" |
    ForEach-Object { ($_ -split '#')[0].Trim() } |
    Where-Object { $_ -ne "" } |
    ForEach-Object { ($_ -split '\s+')[0] })
foreach ($n in $names) {
    if ($n -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$') { throw "Ogiltigt namn i secrets.list: $n" }
}
$present = @(Invoke-Remote "ls -1 $dir 2>/dev/null; true")

$todo = if ($All) { $names } else { @($names | Where-Object { $present -notcontains $_ }) }
if ($todo.Count -eq 0) {
    Write-Host "Inget att göra: alla $($names.Count) hemligheter finns redan på servern (-All för att ersätta)." -ForegroundColor Green
    return
}
Write-Host "Förseglade/saknade hemligheter: $($todo -join ', ')"
Write-Host "Kopiera värdet ur RoboForm. Inmatningen visas inte.`n"

$failed = @()
foreach ($name in $todo) {
    $secure = Read-Host -Prompt "Värde för '$name'" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        if ([string]::IsNullOrWhiteSpace($plain)) { Write-Warning "Tomt värde, hoppar över $name"; $failed += $name; continue }
        # Värdet skickas som base64 (ren ASCII) via stdin: PowerShell 5.1 lägger annars till BOM och CRLF
        # och kan förvanska å/ä/ö. Servern avkodar och skriver filen med rättigheter 600.
        $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($plain))
        # tr -cd släpper BOM/CR/LF innan avkodning; skriver via temp-fil och vägrar tom hemlighet (annars blev filen 0 byte).
        $b64 | & ssh @sshOpts $Server "umask 077 && tr -cd 'A-Za-z0-9+/=' | base64 -d > $dir/.$name.tmp && test -s $dir/.$name.tmp && mv $dir/.$name.tmp $dir/$name || { rm -f $dir/.$name.tmp; exit 1; }"
        if ($LASTEXITCODE -ne 0) { Write-Warning "Kunde inte skriva $name"; $failed += $name; continue }
        Write-Host "  ok: $name" -ForegroundColor Green
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        $plain = $null; $b64 = $null; $secure.Dispose()
    }
}

$nowPresent = @(Invoke-Remote "ls -1 $dir 2>/dev/null; true")
$still = @($names | Where-Object { $nowPresent -notcontains $_ })
if ($still.Count -eq 0 -and $failed.Count -eq 0) {
    Write-Host "`nUpplåst: alla $($names.Count) hemligheter finns på servern." -ForegroundColor Green
} else {
    Write-Host "`nFortfarande saknas: $($still -join ', ')" -ForegroundColor Yellow
    exit 1
}
