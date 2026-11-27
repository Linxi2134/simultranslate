# 用 Windows SAPI 合成演示音频（中文 Huihui / 英文 Zira），16kHz 16bit 单声道
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "assets"
New-Item -ItemType Directory -Force -Path $out | Out-Null

function New-Wav($text, $voice, $file) {
    $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $s.SelectVoice($voice)
    $s.Rate = 0
    $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
    $path = Join-Path $out $file
    $s.SetOutputToWaveFile($path, $fmt)
    $s.Speak($text)
    $s.Dispose()
    Write-Output "written $path"
}

$zh = "大家好，欢迎参加今天的会议。我们接下来讨论人工智能在实时翻译中的应用。这套系统全部在本地运行，不需要联网，延迟很低，可以边听边翻译。"
$en = "Hello everyone, welcome to today's meeting. We will discuss how small language models power real time translation on an ordinary laptop. The system runs fully offline with low latency, so you can listen and read at the same time."

New-Wav $zh "Microsoft Huihui Desktop" "demo_zh.wav"
New-Wav $en "Microsoft Zira Desktop" "demo_en.wav"
