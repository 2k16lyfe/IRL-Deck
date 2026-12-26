# IRLDeck

Self-hosted IRL streaming toolkit for Twitch, running in Docker.

Your phone and desktop OBS send video to this server, and only the server sends to Twitch, so you can switch between them without ending the stream.

```
Desktop OBS ──┐
              ├─> IRLDeck (OBS in Docker) ──> Twitch
Phone ────────┘
```

## Features
- Web dashboard: start/stop, scenes, preview, 60 s bitrate graph, audio
- Add ingests and copy their SRT or RTMP links
- Automatic low-bitrate and BRB switching for the Phone ingest
- Editable BRB and Privacy screens
- Browser overlays
- Multistream to Twitch, YouTube, Kick or any RTMP(S) server, with on/off switches
- One-tap Privacy button and adjustable BRB limits
- Auto-fix when the phone signal drops and returns
- 1080p30 at 6000 kbps

## Requirements
- Windows with Docker Desktop (WSL 2), x86 64-bit
- A CPU that can encode 1080p30 in software, and about 8 Mbps spare upload
- To stream away from home: [Tailscale](https://tailscale.com) on the PC and phone

## Setup
1. Copy `.env.example` to `.env` and fill it in.
2. Run `docker compose up -d --build` (the first build is slow).
3. In an Administrator PowerShell, run the commands in `firewall.ps1`.
4. Open `http://YOUR_PC_IP:8787` and sign in as `me`.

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
- Don't forward these ports on your router. The dashboard uses plain HTTP, so reach it over your LAN or Tailscale.

## Limits
No cellular bonding (SRTLA). SRT from Moblin has not connected reliably, so use RTMP. The PC must stay on while you stream.

Built on [OBS Studio](https://obsproject.com), [MediaMTX](https://github.com/bluenviron/mediamtx) and [NOALBS](https://github.com/NOALBS/nginx-obs-automatic-low-bitrate-switching). Not affiliated with IRLToolkit or Twitch.
