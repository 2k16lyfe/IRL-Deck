# IRLDeck

Self-hosted IRL streaming toolkit for Twitch, running in Docker.

Your phone and desktop OBS send video to this server, and only the server sends to Twitch, so you can switch between them without ending the stream.

```
Desktop OBS ──┐
              ├─> IRLDeck (OBS in Docker) ──> Twitch
Phone ────────┘
```

> **The Docker version is limited in quality and somewhat deprecated until there is a workaround.** It draws and encodes video on the CPU, so 1080p60 is not realistic; use 1080p30 or 720p. For 1080p60, use the [Windows app](windows/), which can use your graphics card.

## Features
**Streaming**
- Switch between desktop OBS and your phone without ending the stream
- SRT and RTMP ingests; add or delete your own, with one-tap copy links
- Multistream to Twitch, YouTube, Kick or any RTMP(S) server, with names, edit and on/off switches
- Choose 1080p or 720p, 30 or 60 fps, and the bitrate (60 fps needs the Windows app with a graphics card)
- Optional separate bitrate per platform (re-encodes on the CPU)

**Staying live**
- Automatic low-bitrate and BRB switching for the Phone ingest, with adjustable limits
- Auto-fix when the signal drops and returns, to limit built-up delay
- BRB and Privacy screens with your own message and picture, plus a one-tap Privacy button
- BRB clips: upload your own or pull your top Twitch clips
- Phone alerts through ntfy or a Discord webhook

**Dashboard**
- Start and stop, scenes, per-ingest mute, unmute, fix and show
- Snapshot preview or smooth live video, and a 60-second bitrate graph
- Web overlays: add a link, pick an ingest or All, drag to move and resize
- Change your Twitch stream title and post a go-live message to Discord
- Audio levels and source toggles
- Ingest dock for desktop OBS: switch ingests without opening the dashboard
- Collapsible Settings, and Add to Home Screen on phones
- Pop out the full OBS screen (Docker)

**Windows app** (in [`windows/`](windows/))
- No Docker: runs from the tray with Start and Stop
- Its own OBS, so you can stream from the same PC, with an Open my OBS button
- Change password, start with Windows, start the server automatically

## Requirements
- Windows with Docker Desktop (WSL 2), x86 64-bit
- A CPU that can encode 1080p30 in software, and about 8 Mbps spare upload
- To stream away from home: a VPN such as Tailscale or WireGuard, or port forwarding

## Windows (no Docker)
Download `windows-irldeck-x.x.x.zip` from [Releases](../../releases), unzip it and double-click `install.bat`. The steps below are for Docker.

## Setup
1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) with WSL 2 and start it.
2. Download this repo (**Code > Download ZIP**) and unzip it.
3. Copy `.env.example` to `.env` and set:
   - `DASH_PASSWORD`: your own password, at least 10 characters
   - `PC_IP`: the address your phone will use to reach the PC (see below)
   - `STREAM_KEY`: optional, you can add destinations in the dashboard
4. In PowerShell, inside the folder, run `docker compose up -d --build`. The first build takes a while.
5. In an **Administrator** PowerShell, run the commands in `firewall.ps1`.
6. Open `http://YOUR_PC_IP:8787` and sign in as `me`.
7. Set your PC to never sleep while streaming.

To update, replace the files (keep `.env` and `data/`) and run step 4 again while you're not live.

## Streaming away from home
### Recommended: a VPN tunnel
No router ports needed for video, and the dashboard stays private.
- **[Tailscale](https://tailscale.com/download)** (easiest): install it on the PC and phone, sign in to the same account, and use the PC's `100.x.x.x` address as `PC_IP`. If you already run a subnet router, the PC's LAN address works too.
- **[WireGuard](https://www.wireguard.com/)**: run a WireGuard server at home, connect your phone to it, and use the PC's address as reached through the tunnel.

### Alternative: port forwarding
Give the PC a fixed LAN address, then forward only these on your router:

| Port | Protocol | Use |
|------|----------|-----|
| 8890 | UDP | SRT video in |
| 1935 | TCP | RTMP video in |

Use your public IP or a dynamic DNS name as `PC_IP`. This won't work if your provider uses CGNAT.

**Never forward 8787 (dashboard) or 6080 (OBS screen).** RTMP and SRT here are not encrypted, so anyone who gets an ingest link can send video to it.

### Firewall note
`firewall.ps1` only allows RTMP and the dashboard from your local subnet and Tailscale. For port forwarding, or a WireGuard setup on a different subnet, also run this as Administrator:

```powershell
New-NetFirewallRule -DisplayName "IRLDeck RTMP any" -Direction Inbound -Protocol TCP -LocalPort 1935 -Action Allow
```

For WireGuard on a different subnet, add that subnet to the dashboard rule in `firewall.ps1` too.

## Connecting
**Phone (Moblin):** tap **Copy RTMP** on the Phone ingest. URL is everything up to `/live`; stream key is the part after it. Set 1080p.

**Desktop OBS:** Settings > Stream > Custom. Paste the PC ingest's SRT link as the server and leave the key empty. If it won't connect, use RTMP, split the same way as above.

## Streaming
1. Send video from OBS or your phone.
2. Pick **Desktop** or **IRL**, then **Start**.
3. To switch, start the other device, tap its scene, then stop the first.

## Destinations
Add your stream keys under **Destinations** in the dashboard. `STREAM_KEY` in `.env` is only used to create the first Twitch destination. Each destination uses about 6 Mbps of upload. Check each service's simulcasting rules.

## Troubleshooting
- Logs: `docker compose logs --since 5m`
- SRT won't connect: try RTMP
- Delay building up: tap **Fix**, or restart the stream on your phone
- Test without going live: add `?bandwidthtest=true` to your stream key
- Full OBS screen, on the PC only: `http://localhost:6080/vnc.html`

## Security
- Never share `.env`, the `data` folder or ingest links.
- The dashboard uses plain HTTP, so only reach it over your LAN or a VPN.

## Limits
No cellular bonding (SRTLA). SRT from Moblin has not connected reliably, so use RTMP. The PC must stay on while you stream.

Built on [OBS Studio](https://obsproject.com), [MediaMTX](https://github.com/bluenviron/mediamtx) and [NOALBS](https://github.com/NOALBS/nginx-obs-automatic-low-bitrate-switching). Not affiliated with IRLToolkit or Twitch.
