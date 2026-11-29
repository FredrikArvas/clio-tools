# run_piper_tts.ps1 — Kör lokal Piper TTS på ett rensat manus-txt
# Förutsätter: piper_setup.ps1 körts, ffmpeg i PATH
#
# Användning:
#   .\run_piper_tts.ps1 -InputTxt "C:\...\manus_tts.txt" -OutputMp3 "C:\...\manus_NARRAT.mp3"

param(
    [Parameter(Mandatory)][string]$InputTxt,
    [Parameter(Mandatory)][string]$OutputMp3
)

$PiperExe  = "$PSScriptRoot\piper-bin\piper.exe"
$VoiceOnnx = "$PSScriptRoot\..\config\piper-voices\sv_SE-nst-medium.onnx"
$TmpWav    = "$env:TEMP\piper_out.wav"
$Ffmpeg    = "C:\Program Files\digiKam\ffmpeg.exe"

if (-not (Test-Path $PiperExe))  { Write-Error "Piper saknas — kör piper_setup.ps1 först"; exit 1 }
if (-not (Test-Path $VoiceOnnx)) { Write-Error "Röstmodell saknas — kör piper_setup.ps1 först"; exit 1 }
if (-not (Test-Path $InputTxt))  { Write-Error "Textfil saknas: $InputTxt"; exit 1 }

Write-Host "Kör Piper TTS..."
Get-Content $InputTxt -Raw -Encoding UTF8 | & $PiperExe --model $VoiceOnnx --output_file $TmpWav
if ($LASTEXITCODE -ne 0) { Write-Error "Piper misslyckades"; exit 1 }

Write-Host "Konverterar WAV -> MP3..."
& $Ffmpeg -y -i $TmpWav -codec:a libmp3lame -q:a 4 $OutputMp3
if ($LASTEXITCODE -ne 0) { Write-Error "ffmpeg misslyckades"; exit 1 }

Remove-Item $TmpWav -ErrorAction SilentlyContinue
Write-Host "Klar: $OutputMp3"
