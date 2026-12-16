# Builds the Windows installer of Server Link (GitHub Actions, windows-latest):
# PyInstaller makes the programs, ffmpeg/ffplay and whisper.cpp go in "tools", Inno Setup
# makes out\server-link-VERSION-windows-setup.exe.
param([string]$Version = "0.0.0")
$ErrorActionPreference = "Stop"
$root = Resolve-Path "$PSScriptRoot\..\.."
Set-Location $root

python -m pip install --upgrade pip
python -m pip install pyinstaller PyQt6 zeroconf cryptography
Set-Content -Path VERSION -Value $Version -NoNewline

python -m PyInstaller --noconfirm --clean --distpath dist --workpath build packaging\windows\server-link.spec
$app = "dist\Server Link"
Copy-Item VERSION "$app\VERSION"
$tools = New-Item -ItemType Directory -Force "$app\tools"

# ffmpeg + ffplay (BtbN's GPL builds: H.264, dshow, gdigrab, sdl2)
$ff = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
Invoke-WebRequest $ff -OutFile ffmpeg.zip
Expand-Archive ffmpeg.zip -DestinationPath ffmpeg-x -Force
Get-ChildItem ffmpeg-x -Recurse -Include ffmpeg.exe, ffplay.exe, ffprobe.exe | Copy-Item -Destination $tools

# whisper.cpp (speech to text; its model is downloaded the first time it's used)
$headers = @{ Authorization = "Bearer $env:GH_TOKEN" }
$asset = $null
$rels = Invoke-RestMethod -Headers $headers "https://api.github.com/repos/ggml-org/whisper.cpp/releases?per_page=15"
foreach ($rel in $rels) {
  Write-Host "whisper.cpp $($rel.tag_name): $(($rel.assets | ForEach-Object { $_.name }) -join ', ')"
  $asset = $rel.assets | Where-Object { $_.name -match '^whisper-bin-x64\.zip$' } | Select-Object -First 1
  if (-not $asset) { $asset = $rel.assets | Where-Object { $_.name -match 'bin-x64\.zip$' -and $_.name -notmatch 'cublas|cuda' } | Select-Object -First 1 }
  if ($asset) { break }
}
if ($asset) {
  Write-Host "Using $($asset.browser_download_url)"
  Invoke-WebRequest $asset.browser_download_url -OutFile whisper.zip
  Expand-Archive whisper.zip -DestinationPath whisper-x -Force
  $cli = Get-ChildItem whisper-x -Recurse -Filter whisper-cli.exe | Select-Object -First 1
  if (-not $cli) { Write-Warning "whisper-cli.exe is not in $($asset.name)" } else {
  Copy-Item "$($cli.DirectoryName)\*" -Destination $tools -Include *.exe, *.dll -Force }
} else {
  Write-Warning "No whisper.cpp Windows build found: speech to text will not be in this installer."
}

# the programs start, and their command line answers
& "$app\server-link.exe" --help | Select-Object -First 3
if ($LASTEXITCODE -ne 0) { throw "server-link.exe --help failed" }
& "$app\tools\ffmpeg.exe" -hide_banner -version | Select-Object -First 1

$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) { choco install innosetup -y --no-progress; }
& $iscc "/DAppVersion=$Version" packaging\windows\server-link.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
Get-ChildItem out
