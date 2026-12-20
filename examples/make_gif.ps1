# Turn <example>/out/frames/*.png (from an example's render script) into <example>/out/<name>.gif.
#   pwsh -NoProfile -File examples/make_gif.ps1 -Example planetary_gearbox -Name gearbox
# Two-pass palette for clean colours, loops forever. Needs ffmpeg on PATH.
#Requires -Version 7
param(
    [Parameter(Mandatory)][string]$Example,
    [Parameter(Mandatory)][string]$Name,
    [int]$Width = 420,
    [int]$Fps = 24
)
$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot $Example 'out'
$ffmpeg = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ffmpeg) { throw 'ffmpeg not found on PATH (scoop install ffmpeg)' }
$frames = Join-Path $out 'frames/f%03d.png'
$palette = Join-Path $out 'palette.png'
$gif = Join-Path $out "$Name.gif"
& $ffmpeg -y -loglevel error -framerate $Fps -i $frames -vf "scale=${Width}:-1:flags=lanczos,palettegen=stats_mode=diff" $palette
& $ffmpeg -y -loglevel error -framerate $Fps -i $frames -i $palette -lavfi "scale=${Width}:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=sierra2_4a" -loop 0 $gif
Remove-Item $palette
"wrote $gif ($([int]((Get-Item $gif).Length / 1KB)) KB)"
