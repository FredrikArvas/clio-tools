# piper_setup.ps1 — Ladda ner Piper-binary och svensk röstmodell (NST)
# Kör en gång: .\piper_setup.ps1
# Kräver: Python 3.x, ffmpeg i PATH eller angiven nedan

$PiperDir  = "$PSScriptRoot\piper-bin"
$VoiceDir  = "$PSScriptRoot\..\config\piper-voices"
$PiperZip  = "$env:TEMP\piper_windows.zip"
$PiperExe  = "$PiperDir\piper.exe"

$VoiceBase = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/sv/sv_SE/nst/medium"
$VoiceName = "sv_SE-nst-medium"

New-Item -ItemType Directory -Force -Path $PiperDir | Out-Null
New-Item -ItemType Directory -Force -Path $VoiceDir | Out-Null

# Ladda ner Piper-binary om den saknas
if (-not (Test-Path $PiperExe)) {
    Write-Host "Laddar ner Piper Windows-binary..."
    $release = "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip"
    Invoke-WebRequest -Uri $release -OutFile $PiperZip
    Expand-Archive -Path $PiperZip -DestinationPath $PiperDir -Force
    Remove-Item $PiperZip
    Write-Host "Piper installerat: $PiperExe"
} else {
    Write-Host "Piper finns redan: $PiperExe"
}

# Ladda ner röstmodell om den saknas
$OnnxFile = "$VoiceDir\$VoiceName.onnx"
$JsonFile = "$VoiceDir\$VoiceName.onnx.json"

if (-not (Test-Path $OnnxFile)) {
    Write-Host "Laddar ner röst: $VoiceName..."
    Invoke-WebRequest -Uri "$VoiceBase/$VoiceName.onnx?download=true" -OutFile $OnnxFile
    Invoke-WebRequest -Uri "$VoiceBase/$VoiceName.onnx.json?download=true" -OutFile $JsonFile
    Write-Host "Röst sparad: $OnnxFile"
} else {
    Write-Host "Röst finns redan: $OnnxFile"
}

Write-Host "`nKlart. Kör TTS med: .\run_piper_tts.ps1"
