# Synthesize lines with Windows OneCore voices (WinRT). Called by tools/tts_scenario.py.
# Usage: powershell -NoProfile -File tts_winrt.ps1 -Jobs jobs.json
# jobs.json: [{"voice":"Microsoft Ichiro","ssml":"<speak ...>","out":"C:\\...\\0001.wav"}, ...]
param([Parameter(Mandatory = $true)][string]$Jobs)
$ErrorActionPreference = 'Stop'

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1

function Await($op, [Type]$resultType) {
    $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
    $task.Wait() | Out-Null
    return $task.Result
}

[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null

$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
$jobList = Get-Content -Raw -Encoding UTF8 $Jobs | ConvertFrom-Json

foreach ($job in $jobList) {
    $voice = $voices | Where-Object { $_.DisplayName -eq $job.voice } | Select-Object -First 1
    if (-not $voice) { throw "voice not installed: $($job.voice)" }
    $synth.Voice = $voice
    $stream = Await ($synth.SynthesizeSsmlToStreamAsync($job.ssml)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $size = [uint32]$stream.Size
    $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
    Await ($reader.LoadAsync($size)) ([uint32]) | Out-Null
    $bytes = New-Object byte[] $size
    $reader.ReadBytes($bytes)
    [System.IO.File]::WriteAllBytes($job.out, $bytes)
    $reader.Dispose()
    $stream.Dispose()
}
Write-Output "synthesized $($jobList.Count) lines"
