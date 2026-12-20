# Turn out/frames/*.png (from render_gearbox.py) into out/gearbox.gif with ffmpeg.
# Two-pass palette for clean colours; 24 fps, 72 frames = one sun revolution, loops forever.
#Requires -Version 7
$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot 'out'
$ffmpeg = (Get-Command ffmpeg -ErrorAction SilentlyContinue).Source
if (-not $ffmpeg) { throw 'ffmpeg not found on PATH (scoop install ffmpeg)' }
$frames = Join-Path $out 'frames/f%03d.png'
$palette = Join-Path $out 'palette.png'
& $ffmpeg -y -loglevel error -framerate 24 -i $frames -vf 'scale=420:-1:flags=lanczos,palettegen=stats_mode=diff' $palette
& $ffmpeg -y -loglevel error -framerate 24 -i $frames -i $palette -lavfi 'scale=420:-1:flags=lanczos[x];[x][1:v]paletteuse=dither=sierra2_4a' -loop 0 (Join-Path $out 'gearbox.gif')
Remove-Item $palette
Get-Item (Join-Path $out 'gearbox.gif') | ForEach-Object { "wrote $($_.FullName) ($([int]($_.Length / 1KB)) KB)" }
