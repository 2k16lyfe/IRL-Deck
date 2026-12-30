# IRLDeck for Windows

1. Download `windows-irldeck-x.x.x.zip` from Releases and unzip it.
2. Double-click `install.bat`.
3. Open **IRLDeck** from the desktop, right-click its tray dot and choose **Start server**.
4. Open http://localhost:8787 and sign in as `me`.

Streaming from the same PC: tray > **Open my OBS**, then in your OBS set Settings > Stream > Custom and paste the PC ingest link.
**1080p60:** the app encodes on your graphics card (NVIDIA, AMD or Intel). In the dashboard set Settings > Stream quality to 1080p, 60 fps, then in the tray choose **Stop server** and **Start server**. Leave per-destination bitrates blank. Your phone or desktop OBS must also send 1080p60.

To update: **Quit** from the tray and run the new `install.bat`. Don't run the Docker version at the same time.
