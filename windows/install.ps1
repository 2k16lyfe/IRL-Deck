# Installs IRLDeck for Windows into %LOCALAPPDATA%\IRLDeck
$ErrorActionPreference = "Stop"; $ProgressPreference = "SilentlyContinue"
$app = "$env:LOCALAPPDATA\IRLDeck"; $tmp = "$env:TEMP\irldeck"; $G = "https://github.com"
New-Item -ItemType Directory -Force $app, "$app\bin", "$app\obs", "$app\data", $tmp | Out-Null
Copy-Item "$PSScriptRoot\*.py", "$PSScriptRoot\tray.pyw", "$PSScriptRoot\noalbs.template.json" $app -Force

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    $env:PATH += ";$env:LOCALAPPDATA\Programs\Python\Launcher"
}
if (-not (Test-Path "$app\venv")) { py -3 -m venv "$app\venv" }
& "$app\venv\Scripts\python.exe" -m pip install --quiet obsws-python yt-dlp pystray pillow
if ($LASTEXITCODE) { throw "Python packages failed to install" }

function Get-Zip($url, $name) {
    Write-Host "Downloading $name..."
    curl.exe -fL -o "$tmp\$name.zip" $url
    if ($LASTEXITCODE) { throw "Download failed: $name" }
    Expand-Archive "$tmp\$name.zip" "$tmp\$name" -Force
}
if (-not (Test-Path "$app\obs\bin\64bit\obs64.exe")) {
    Get-Zip "$G/obsproject/obs-studio/releases/download/32.1.2/OBS-Studio-32.1.2-Windows-x64.zip" obs
    Copy-Item "$tmp\obs\*" "$app\obs" -Recurse -Force
}
New-Item -ItemType File -Force "$app\obs\portable_mode.txt" | Out-Null
# own program name, so the toolkit's OBS is never mistaken for yours
Copy-Item "$app\obs\bin\64bit\obs64.exe" "$app\obs\bin\64bit\irldeck-obs.exe" -Force
Get-Zip "$G/bluenviron/mediamtx/releases/download/v1.23.0/mediamtx_v1.23.0_windows_amd64.zip" mtx
Get-Zip "$G/NOALBS/nginx-obs-automatic-low-bitrate-switching/releases/download/v2.21.3/noalbs-v2.21.3-x86_64-pc-windows-msvc.zip" noalbs
Get-Zip "$G/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip" ffmpeg
foreach ($exe in "mediamtx.exe", "noalbs.exe", "ffmpeg.exe") {
    Get-ChildItem $tmp -Recurse -Filter $exe | Select-Object -First 1 | Copy-Item -Destination "$app\bin" -Force
}

if (-not (Test-Path "$app\.env")) {
    do { $pw = Read-Host "Choose a dashboard password (10+ characters)" } while ($pw.Length -lt 10)
    $key = Read-Host "Twitch stream key (Enter to skip)"
    $ip = Read-Host "Address your phone uses to reach this PC (e.g. 192.168.1.50)"
    Set-Content "$app\.env" "DASH_PASSWORD=$pw`nSTREAM_KEY=$key`nPC_IP=$ip" -Encoding utf8
}

$shell = New-Object -ComObject WScript.Shell
foreach ($dir in [Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs")) {
    $lnk = $shell.CreateShortcut("$dir\IRLDeck.lnk")
    $lnk.TargetPath = "$app\venv\Scripts\pythonw.exe"; $lnk.Arguments = "`"$app\tray.pyw`""; $lnk.WorkingDirectory = $app
    $lnk.Save()
}
Remove-Item $tmp -Recurse -Force
Write-Host "Done. Open 'IRLDeck' from the desktop, then right-click its tray icon > Start server."
