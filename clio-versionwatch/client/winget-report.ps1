# Skickar datorns lista fran "winget upgrade" till clio-versionwatch pa EliteDesk.
# Uppgraderar ingenting. Installeras med install-winget-report.ps1.
param(
    [string]$Server = "clioadmin@100.107.127.104",
    [string]$KeyFile = "$env:USERPROFILE\.ssh\clio_winget_report",
    [switch]$DryRun
)

[Console]::OutputEncoding = [Text.Encoding]::UTF8

$lines = winget upgrade --accept-source-agreements --disable-interactivity
$exitCode = $LASTEXITCODE
$output = ($lines | Out-String -Width 400)

if ($DryRun) {
    $output
    "exit $exitCode"
    return
}

# base64: PowerShell 5.1 lagger annars BOM/CRLF och kodar om text som skickas till ssh.
$message = @{ exit_code = $exitCode; output = $output } | ConvertTo-Json -Compress
$payload = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($message))

$payload | ssh -i $KeyFile -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20 $Server
if ($LASTEXITCODE -ne 0) {
    Write-Error "Rapporten togs inte emot (ssh exit $LASTEXITCODE)."
    exit 1
}
