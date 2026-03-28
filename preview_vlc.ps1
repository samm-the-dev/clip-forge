<#
.SYNOPSIS
    Preview clip candidates in VLC using source video timestamps.
.DESCRIPTION
    Run from a PowerShell terminal:
        .\preview_vlc.ps1 projects\one-piece-s2\cut_manifest.json
        .\preview_vlc.ps1 projects\one-piece-s2\cut_manifest.json -StartAt 5
        .\preview_vlc.ps1 projects\one-piece-s2\cut_manifest.json -Padding 1.5
#>
param(
    [Parameter(Mandatory)][string]$Manifest,
    [float]$Padding = -1,
    [int]$StartAt = 1
)

$VlcPaths = @(
    "C:\Program Files\VideoLAN\VLC\vlc.exe",
    "C:\Program Files (x86)\VideoLAN\VLC\vlc.exe"
)

$vlc = $null
foreach ($p in $VlcPaths) {
    if (Test-Path $p) { $vlc = $p; break }
}
if (-not $vlc) {
    Write-Host "Error: VLC not found." -ForegroundColor Red
    exit 1
}

$entries = Get-Content $Manifest -Raw | ConvertFrom-Json
$total = $entries.Count
Write-Host "Previewing $total clips from $Manifest"
Write-Host "VLC: $vlc`n"

for ($i = 0; $i -lt $total; $i++) {
    $num = $i + 1
    if ($num -lt $StartAt) { continue }

    $entry = $entries[$i]
    $source = $entry.source
    if (-not $source -or -not (Test-Path $source)) {
        Write-Host "  SKIP [$num/$total] $($entry.name): source not found"
        continue
    }

    $pad = if ($Padding -ge 0) { $Padding } else { $entry.padding }
    $start = [Math]::Max(0, $entry.start - $pad)
    $end = $entry.end + $pad

    $startTs = [TimeSpan]::FromSeconds($start).ToString("hh\:mm\:ss\.fff")
    $endTs = [TimeSpan]::FromSeconds($end).ToString("hh\:mm\:ss\.fff")
    $label = $entry.subtitle

    Write-Host "  [$num/$total] $($entry.name)"
    Write-Host "          $startTs -> $endTs  `"$label`""

    $vlcArgs = "--play-and-exit --no-loop --start-time $start --stop-time $end `"$source`""
    Start-Process -FilePath $vlc -ArgumentList $vlcArgs -Wait
}

Write-Host "`nDone."
