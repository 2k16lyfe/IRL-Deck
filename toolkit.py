import base64, hmac, json, os, mimetypes, secrets, select, socket, urllib.error, tempfile, re, struct, zlib, urllib.parse, subprocess, threading, pathlib, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import obsws_python as obs
import ingests

ROOT = pathlib.Path(__file__).parent
CFG = json.loads((ROOT / "settings.json").read_text(encoding="utf-8-sig"))

def client():
    return obs.ReqClient(host="localhost", port=int(os.environ.get("OBS_PORT", 4455)), password=CFG["obs_password"], timeout=5)

FIXED = {"PC": "Desktop", "Phone": "IRL"}
SCENES = ("Desktop", "IRL", "IRL Low", "IRL BRB", "Privacy")

def add_source(c, ing):
    name, scene = ing["name"], FIXED.get(ing["name"], ing["name"])
    source = name if name in FIXED else name + " video"  # OBS: scenes and sources share names
    v = c.get_video_settings()
    fit = {"boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": v.base_width, "boundsHeight": v.base_height}
    cfg = {"is_local_file": False, "input": f"srt://127.0.0.1:8890?streamid=read:{ing['key']}",
           "input_format": "mpegts", "reconnect_delay_sec": 2, "restart_on_activate": False,
           "close_when_inactive": False, "clear_on_media_end": True, "hw_decode": os.name == "nt"}
    if scene not in [x["sceneName"] for x in c.get_scene_list().scenes]:
        c.create_scene(scene)
    if source in [x["inputName"] for x in c.get_input_list().inputs]:
        c.set_input_settings(source, cfg, True)  # also repairs sources from older versions
        return
    item = c.create_input(scene, source, "ffmpeg_source", cfg, True).scene_item_id
    c.set_scene_item_transform(scene, item, fit)
    if name == "Phone":
        low = c.create_scene_item("IRL Low", name).scene_item_id
        c.set_scene_item_transform("IRL Low", low, fit)

SCREENS = {"IRL BRB": "BRB", "Privacy": "Privacy"}

QUALITY = ingests.DATA / "quality.json"
SIZES = {"1080": (1920, 1080), "720": (1280, 720)}

def quality():
    q = {"res": "1080", "fps": 30, "kbps": 6000}
    if QUALITY.exists():
        q.update(json.loads(QUALITY.read_text()))
    return q

def set_quality(c):
    if c.get_stream_status().output_active:
        return  # OBS can't change resolution while live
    q = quality()
    width, height = SIZES[q["res"]]
    # the canvas stays 1080p so overlays keep their places; only the output is scaled
    c.set_video_settings(numerator=q["fps"], denominator=1, base_width=1920, base_height=1080, out_width=width, out_height=height)
    c.set_profile_parameter("SimpleOutput", "VBitrate", str(q["kbps"]))
    c.set_profile_parameter("SimpleOutput", "UseAdvanced", "true")
    c.set_profile_parameter("SimpleOutput", "x264Settings", f"keyint={q['fps'] * 2}")  # keyframe every 2 s
    for scene in [x["sceneName"] for x in c.get_scene_list().scenes]:
        for i in c.get_scene_item_list(scene).scene_items:
            if i["sourceName"].startswith("Overlay "):
                pass  # the person sets overlay size and position
            elif i["sceneItemTransform"]["boundsType"] != "OBS_BOUNDS_NONE":
                c.set_scene_item_transform(scene, i["sceneItemId"], {"boundsWidth": 1920, "boundsHeight": 1080})

def put_source(c, scene, name, kind, cfg, bounds):
    if name in [x["inputName"] for x in c.get_input_list().inputs]:
        c.set_input_settings(name, cfg, True)
        return None
    item = c.create_input(scene, name, kind, cfg, True).scene_item_id
    c.set_scene_item_transform(scene, item, {"boundsType": bounds, "boundsWidth": 1920, "boundsHeight": 1080})
    return item

def put_text(c, scene, text):
    put_source(c, scene, SCREENS[scene] + " text", "text_ft2_source_v2",
        {"text": text, "font": {"face": "Arial" if os.name == "nt" else "DejaVu Sans", "size": 96, "style": "Bold"}}, "OBS_BOUNDS_MAX_ONLY")

def screen_texts(c):
    out = {}
    for scene, short in SCREENS.items():
        try:
            out[scene] = c.get_input_settings(short + " text").input_settings.get("text", "")
        except Exception:
            out[scene] = ""
    return out

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes on Windows
LIMITS = ingests.DATA / "limits.json"
NOALBS = ingests.R / "noalbs" / "config.json"

def limits():
    t = json.loads(NOALBS.read_text())["switcher"]["triggers"]
    return {"low": t["low"], "offline": t["offline"]}

def set_limits(low, offline):
    low, offline = int(low), int(offline)
    if not 0 < offline < low <= 20000:
        raise ValueError("offline must be above 0 and below the low limit")
    LIMITS.write_text(json.dumps({"low": low, "offline": offline}))
    n = json.loads(NOALBS.read_text())
    n["switcher"]["triggers"].update(low=low, offline=offline)
    NOALBS.write_text(json.dumps(n))
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/IM", "noalbs.exe"], capture_output=True, creationflags=NOWIN)
    for p in pathlib.Path("/proc").glob("[0-9]*"):  # run.sh restarts NOALBS with the new limits
        try:
            if (p / "comm").read_text().strip() == "noalbs":
                os.kill(int(p.name), 15)
        except OSError:
            pass

DEST = ingests.DATA / "destinations.json"
procs = {}  # name -> (ffmpeg, target, started)

def dests():
    if not DEST.exists():  # first run: carry over the Twitch key from .env
        key = CFG.get("stream_key")
        save_dests([{"name": "Twitch", "server": CFG["rtmp_url"], "key": key, "on": True}] if key else [])
    return json.loads(DEST.read_text())

def save_dests(d):
    DEST.write_text(json.dumps(d))

def target(d):
    server = d["server"].strip().rstrip("/")
    if "live-video.net" in server:  # Kick's ingest: needs rtmps, port 443 and /app
        server = "rtmps://" + server.split("://")[-1].split("/")[0].split(":")[0] + ":443/app"
    return server + "/" + d["key"].strip()

alerted = {}
errors = {}  # name -> why the last attempt failed, with the key removed

def why_failed(name, url):
    try:
        lines = (ingests.DATA / f"relay-{name}.log").read_text(errors="replace").strip().splitlines()
    except OSError:
        return ""
    text = lines[-1] if lines else ""
    for secret in (url, url.rsplit("/", 1)[-1]):
        text = text.replace(secret, "***")
    return text[-120:]

def relay():
    path = ingests.out_path()
    while True:
        try:
            try:
                ready = json.load(urllib.request.urlopen("http://127.0.0.1:9997/v3/paths/get/" + path, timeout=1))["ready"]
            except Exception:
                ready = False
            want = {d["name"]: (target(d), d.get("kbps", 0)) for d in dests() if d["on"]} if ready else {}
            for name, (p, spec, _) in list(procs.items()):
                if want.get(name) != spec or p.poll() is not None:
                    if p.poll() is not None:
                        errors[name] = why_failed(name, spec[0])
                        print("Destination", name, "stopped:", errors[name], flush=True)
                        if ready and time.monotonic() - alerted.get(name, -999) > 300:
                            alerted[name] = time.monotonic()
                            notify(f"Destination {name} stopped sending")
                    p.kill()
                    p.wait()
                    del procs[name]
            for name, (url, kbps) in want.items():
                if name not in procs:
                    encode = ["-c", "copy"]
                    if kbps:
                        encode = ["-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k",
                                  "-bufsize", f"{kbps * 2}k", "-g", str(quality()["fps"] * 2), "-pix_fmt", "yuv420p", "-c:a", "copy"]
                    with open(ingests.DATA / f"relay-{name}.log", "w") as log:
                        p = subprocess.Popen(creationflags=NOWIN, args=["ffmpeg", "-nostats", "-loglevel", "error", "-i", "rtmp://127.0.0.1:1935/" + path,
                                              *encode, "-f", "flv", url], stderr=log)
                    procs[name] = (p, (url, kbps), time.monotonic())
        except Exception as e:
            print("Relay problem:", type(e).__name__, flush=True)
        time.sleep(3)

def service_of(d):
    if d.get("service"):
        return d["service"]
    for word, svc in (("twitch", "Twitch"), ("youtube", "YouTube"), ("kick", "Kick")):
        if word in (d["name"] + d["server"]).lower():
            return svc
    return "Other"

def dest_state():  # keys are never sent back to the browser
    out = []
    for d in dests():
        p = procs.get(d["name"])
        ok = p and p[0].poll() is None and time.monotonic() - p[2] > 4
        out.append({"name": d["name"], "service": service_of(d), "server": d["server"], "kbps": d.get("kbps", 0), "on": d["on"], "status": "off" if not d["on"] else "sending" if ok else "not sending",
                    "error": "" if ok or not d["on"] else errors.get(d["name"], "")})
    return out

ALERT = ingests.DATA / "alert.txt"
CLIPS = ingests.DATA / "clips"

def alert_url():
    return ALERT.read_text().strip() if ALERT.exists() else ""

def notify(msg):
    url = alert_url()
    if not url:
        return
    def send():
        try:
            discord = "discord" in url
            req = urllib.request.Request(url, (json.dumps({"content": msg}) if discord else msg).encode(),
                {"User-Agent": "IRLDeck/1.0", **({"Content-Type": "application/json"} if discord else {"Title": "IRLDeck"})})
            urllib.request.urlopen(req, timeout=10)
        except Exception as e:
            print("Alert failed:", type(e).__name__, flush=True)
    threading.Thread(target=send, daemon=True).start()

def clips():
    return sorted(f.name for f in CLIPS.glob("*") if f.suffix.lower() in (".mp4", ".mov", ".mkv"))

clip_at = 0
TWITCH = ingests.DATA / "twitch.txt"
pull_status = ""

def twitch_channel():
    return TWITCH.read_text().strip() if TWITCH.exists() else ""

def pull_clips():
    """Download the channel's 10 most viewed clips, then swap them in for the old Twitch ones."""
    global pull_status
    channel = twitch_channel()
    if not channel or pull_status == "Downloading...":
        return
    pull_status = "Downloading..."
    try:
        CLIPS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ingests.DATA) as tmp:
            subprocess.run(creationflags=NOWIN, args=["yt-dlp", "--quiet", "--no-warnings", "--playlist-end", "10", "-f", "best[height<=1080]/best",
                "-o", tmp + "/twitch-%(id)s.%(ext)s", f"https://www.twitch.tv/{channel}/clips?filter=clips&range=all"],
                timeout=900, capture_output=True)
            new = list(pathlib.Path(tmp).glob("*.mp4"))
            if not new:
                pull_status = "No clips downloaded. Check the channel name, or try again."
                return
            if twitch_channel() != channel:
                pull_status = ""
                return
            for old in CLIPS.glob("twitch-*"):
                old.unlink()
            for f in new:
                f.rename(CLIPS / f.name)
        pull_status = f"Got {len(new)} clips"
    except Exception as e:
        pull_status = "Download failed: " + type(e).__name__
        print(pull_status, flush=True)

def play_clips(c, entered):
    """While BRB is on screen, play the saved clips one after another, with the message along the bottom."""
    global clip_at
    files = clips()
    names = [x["inputName"] for x in c.get_input_list().inputs]
    text = c.get_scene_item_id("IRL BRB", "BRB text").scene_item_id if "BRB text" in names else None
    if entered and text is not None:
        c.set_scene_item_transform("IRL BRB", text, {"positionY": 900 if files else 0, "boundsHeight": 150 if files else 1080})
    if not files:
        if "BRB clip" in names:
            c.remove_input("BRB clip")
        return
    if not entered and c.get_media_input_status("BRB clip").media_state not in ("OBS_MEDIA_STATE_ENDED", "OBS_MEDIA_STATE_ERROR"):
        return
    clip_at = (clip_at + 1) % len(files)
    cfg = {"is_local_file": True, "local_file": str(CLIPS / files[clip_at]), "looping": False, "restart_on_activate": False}
    put_source(c, "IRL BRB", "BRB clip", "ffmpeg_source", cfg, "OBS_BOUNDS_SCALE_INNER")
    if text is not None:
        c.set_scene_item_index("IRL BRB", text, len(c.get_scene_item_list("IRL BRB").scene_items) - 1)
    c.trigger_media_input_action("BRB clip", "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_RESTART")

def fix_phone(c, why):
    print("Auto fix:", why, flush=True)
    c.trigger_media_input_action("Phone", "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_RESTART")

def watch():
    """Fix the phone source around BRB, and drop a connection that stalled so queued video isn't played late."""
    phone = next(i["key"] for i in ingests.load() if i["name"] == "Phone")
    was_scene, was_ready, seen, conn, bad = None, False, None, None, False
    while True:
        time.sleep(1)
        try:
            try:
                info = json.load(urllib.request.urlopen("http://127.0.0.1:9997/v3/paths/get/" + phone, timeout=1))
            except Exception:
                info = {}
            ready, src, total = info.get("ready", False), info.get("source") or {}, info.get("bytesReceived", 0)
            rate = (total - seen[0]) * 8 / 1000 / (time.time() - seen[1]) if seen else 0
            seen = total, time.time()
            c = client()
            scene = c.get_current_program_scene().current_program_scene_name
            live = c.get_stream_status().output_active
            if scene == "IRL BRB":
                if was_scene != scene and live:
                    notify("Phone signal lost, BRB is on screen")
                try:
                    play_clips(c, was_scene != scene)
                except Exception as e:
                    print("Clip skipped:", e, flush=True)
                if was_scene != scene:
                    conn, bad = src.get("id"), False
                    fix_phone(c, "switched to BRB")
                bad = bad or not ready or rate < limits()["offline"]
            if ready and not was_ready:
                fix_phone(c, "phone is back")
            elif was_scene == "IRL BRB" and scene in ("IRL", "IRL Low"):
                fix_phone(c, "leaving BRB")
                # same connection as before the stall: kick it so the phone reconnects without its backlog
                kind = {"rtmpConn": "rtmpconns", "srtConn": "srtconns"}.get(src.get("type"))
                if bad and kind and src.get("id") == conn:
                    print("Auto fix: reconnecting the phone to drop delay", flush=True)
                    urllib.request.urlopen(urllib.request.Request(
                        f"http://127.0.0.1:9997/v3/{kind}/kick/{conn}", method="POST"), timeout=2)
            if was_scene == "IRL BRB" and scene != was_scene:
                if "BRB clip" in [x["inputName"] for x in c.get_input_list().inputs]:
                    c.trigger_media_input_action("BRB clip", "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_STOP")
                if live and scene in ("IRL", "IRL Low"):
                    notify("Phone is back")
            was_scene, was_ready = scene, ready
        except Exception as e:
            print("Auto fix skipped:", e, flush=True)

TW_ID = os.environ.get("TWITCH_ID_URL", "https://id.twitch.tv/oauth2")
TW_API = os.environ.get("TWITCH_API_URL", "https://api.twitch.tv/helix")
AUTH = ingests.DATA / "twitch_auth.json"
GOLIVE = ingests.DATA / "golive.json"
login = {}  # code shown to the user while Twitch login is pending

def post_form(url, **fields):
    return json.load(urllib.request.urlopen(url, urllib.parse.urlencode(fields).encode(), timeout=10))

def save_tokens(client_id, t):
    AUTH.write_text(json.dumps({"client_id": client_id, "access": t["access_token"], "refresh": t["refresh_token"]}))

def twitch_login(client_id):
    d = post_form(TW_ID + "/device", client_id=client_id, scopes="channel:manage:broadcast")
    login.update(code=d["user_code"], url=d["verification_uri"], device=d["device_code"])
    def wait():
        for _ in range(d.get("expires_in", 1800) // d.get("interval", 5)):
            time.sleep(d.get("interval", 5))
            if login.get("device") != d["device_code"]:
                return
            try:
                save_tokens(client_id, post_form(TW_ID + "/token", client_id=client_id, device_code=d["device_code"],
                    scopes="channel:manage:broadcast", grant_type="urn:ietf:params:oauth:grant-type:device_code"))
                break
            except Exception:
                pass  # not approved yet
        login.clear()
    threading.Thread(target=wait, daemon=True).start()

def twitch_call(method, path, body=None, retry=True):
    a = json.loads(AUTH.read_text())
    req = urllib.request.Request(TW_API + path, json.dumps(body).encode() if body else None, method=method,
        headers={"Authorization": "Bearer " + a["access"], "Client-Id": a["client_id"], "Content-Type": "application/json"})
    try:
        data = urllib.request.urlopen(req, timeout=10).read()
    except urllib.error.HTTPError as e:
        if e.code != 401 or not retry:
            raise
        save_tokens(a["client_id"], post_form(TW_ID + "/token", client_id=a["client_id"],
            grant_type="refresh_token", refresh_token=a["refresh"]))
        return twitch_call(method, path, body, False)
    return json.loads(data) if data else {}

def set_title(title):
    if not AUTH.exists():
        raise ValueError("connect Twitch first")
    if not 0 < len(title) <= 140:
        raise ValueError("title must be 1 to 140 characters")
    user = twitch_call("GET", "/users")["data"][0]["id"]
    twitch_call("PATCH", "/channels?broadcaster_id=" + user, {"title": title})

def golive():
    return json.loads(GOLIVE.read_text()) if GOLIVE.exists() else {"url": "", "msg": ""}

def announce():
    g = golive()
    if not (g["url"] and g["msg"]):
        return
    def send():
        try:
            urllib.request.urlopen(urllib.request.Request(g["url"], json.dumps({"content": g["msg"]}).encode(),
                {"Content-Type": "application/json", "User-Agent": "IRLDeck/1.0"}), timeout=10)
        except Exception as e:
            print("Go-live message failed:", type(e).__name__, flush=True)
    threading.Thread(target=send, daemon=True).start()

OVERLAY_SCENES = ("Desktop", "IRL", "IRL Low")  # never on Privacy

def overlay_items(c, name):
    for scene in [x["sceneName"] for x in c.get_scene_list().scenes]:
        for i in c.get_scene_item_list(scene).scene_items:
            if i["sourceName"] == name:
                yield scene, i

def web_sources(c):
    return sorted(x["inputName"] for x in c.get_input_list().inputs if x["inputKind"] == "browser_source")

def overlays(c):
    out = []
    for name in web_sources(c):
        if True:
            try:
                cfg = c.get_input_settings(name).input_settings
                items = list(overlay_items(c, name))
                t = items[0][1]["sceneItemTransform"] if items else {}
                out.append({"name": name, "ingest": ingest_of([sc for sc, _ in items]), "label": urllib.parse.urlparse(cfg.get("url", "")).hostname or "overlay",
                    "x": int(t.get("positionX", 0)), "y": int(t.get("positionY", 0)),
                    "w": cfg.get("width", 800), "h": cfg.get("height", 600)})
            except Exception:
                pass  # being removed
    return out

def scenes_for(ingest):
    if ingest == "All":  # every ingest's scenes; never Privacy or BRB
        return [sc for x in ingests.load() for sc in scenes_for(x["name"])]
    if ingest not in [x["name"] for x in ingests.load()]:
        raise ValueError("pick an ingest")
    return {"PC": ["Desktop"], "Phone": ["IRL", "IRL Low"]}.get(ingest, [ingest])

def ingest_of(scenes):
    if len(ingests.load()) > 1 and set(scenes) == set(scenes_for("All")):
        return "All"
    for x in ingests.load():
        if set(scenes) == set(scenes_for(x["name"])):
            return x["name"]
    return "Several"  # an overlay from an older version

def assign_overlay(c, name, ingest):
    wanted = scenes_for(ingest)
    have = list(overlay_items(c, name))
    for scene in wanted:  # add first: OBS drops a source that has no scene left
        if scene not in [sc for sc, _ in have]:
            c.create_scene_item(scene, name)
    for scene, i in have:
        if scene not in wanted:
            c.remove_scene_item(scene, i["sceneItemId"])

def add_overlay(c, url, ingest):
    name = f"Overlay {int(time.time() * 1000)}"
    wanted = scenes_for(ingest)
    c.create_input(wanted[0], name, "browser_source", {"url": url, "width": 600, "height": 700}, True)
    assign_overlay(c, name, ingest)
    place_overlay(c, name, {"x": 40, "y": 340, "w": 600, "h": 700})

def place_overlay(c, name, box):
    w, h = max(100, min(int(box["w"]), 1920)), max(100, min(int(box["h"]), 1080))
    x, y = max(0, min(int(box["x"]), 1920 - w)), max(0, min(int(box["y"]), 1080 - h))
    c.set_input_settings(name, {"width": w, "height": h}, True)
    for scene, i in overlay_items(c, name):
        c.set_scene_item_transform(scene, i["sceneItemId"], {"positionX": x, "positionY": y})

def make_scenes(c):
    have = [s["sceneName"] for s in c.get_scene_list().scenes]
    for name in SCENES:
        if name not in have:
            c.create_scene(name)
    for ing in ingests.load():
        add_source(c, ing)
    if not c.get_scene_item_list("IRL BRB").scene_items:  # never overwrites your own BRB screen
        put_text(c, "IRL BRB", "Disconnected, BRB")
    elif screen_texts(c)["IRL BRB"] == "Connection dropped, please wait":
        put_text(c, "IRL BRB", "Disconnected, BRB")
    set_quality(c)
    # OBS sends one stream to this server; relay() copies it to each destination
    if not c.get_stream_status().output_active:
        c.set_stream_service_settings("rtmp_custom", {"server": "rtmp://127.0.0.1:1935/out", "key": ingests.out_path()[4:]})
    if c.get_current_program_scene().current_program_scene_name not in SCENES + tuple(x["name"] for x in ingests.load()):
        c.set_current_program_scene("Desktop")

last = {}  # bytes received, time

def kbps(key):
    try:
        n = json.load(urllib.request.urlopen("http://127.0.0.1:9997/v3/paths/get/" + key, timeout=1))["bytesReceived"]
    except Exception:
        return 0
    now = time.monotonic()
    old = last.get(key)
    rate = max(0, (n - old[0]) * 8 / 1000 / (now - old[1])) if old else 0
    last[key] = n, now
    return round(rate)

def source_of(name):
    return name if name in FIXED else name + " video"

def muted(c, name):
    try:
        return c.get_input_mute(source_of(name)).input_muted
    except Exception:
        return False

def preview(c, scene):
    try:
        return c.get_source_screenshot(scene, "jpg", *((1920, 1080, 80) if getattr(c, "hd", False) else (480, 270, 50))).image_data
    except Exception:
        return ""  # no picture yet

def state(c):
    ing = [dict(i, kbps=kbps(i["key"]), fixed=i["name"] in FIXED, muted=muted(c, i["name"])) for i in ingests.load()]
    scene = c.get_current_program_scene().current_program_scene_name
    st = c.get_stream_status()
    audio = []
    for i in c.get_input_list().inputs:
        n = i["inputName"]
        try:
            audio.append([n, c.get_input_mute(n).input_muted, round(c.get_input_volume(n).input_volume_db)])
        except Exception:
            pass  # not an audio source
    return {"scene": scene, "live": st.output_active, "time": st.output_timecode[:8],
            "dropped": st.output_skipped_frames, "cpu": round(c.get_stats().cpu_usage), "dock": dock_key(), "quality": quality(), "hls": HLS_TOKEN, "novnc": NOVNC.is_dir(), "twitch": {"linked": AUTH.exists(), "code": login.get("code", ""), "url": login.get("url", "")}, "golivemsg": golive()["msg"], "overlays": overlays(c), "clips": clips(), "channel": twitch_channel(), "pull": pull_status, "alerts": bool(alert_url()), "dests": dest_state(), "limits": limits(), "screens": screen_texts(c), "ingests": ing, "host": CFG["host"], "kbps": next(i["kbps"] for i in ing if i["name"] == "Phone"),
            "scenes": [x["sceneName"] for x in c.get_scene_list().scenes][::-1],
            "items": [[x["sceneItemId"], x["sourceName"], x["sceneItemEnabled"]]
                      for x in c.get_scene_item_list(scene).scene_items],
            "audio": audio,
            "img": preview(c, scene)}

def act(cmd):
    c, a, v = client(), cmd.get("a"), cmd.get("v")
    c.hd = bool(cmd.get("hd"))  # chosen per device, under Settings
    if a == "scene":
        c.set_current_program_scene(v)
    elif a == "add":
        name, items = str(v).strip(), ingests.load()
        used = [x["sceneName"] for x in c.get_scene_list().scenes] + [x["inputName"] for x in c.get_input_list().inputs]
        if not (0 < len(name) <= 20 and name.replace(" ", "").isalnum()) or name.lower() in [u.lower() for u in used]:
            raise ValueError("use a new name, letters and numbers only")
        everywhere = [o["name"] for o in overlays(c) if o["ingest"] == "All"]
        ing = ingests.new(name)
        ingests.save(items + [ing])
        add_source(c, ing)
        for overlay in everywhere:  # "All" overlays show on the new ingest too
            assign_overlay(c, overlay, "All")
            for scene, i in overlay_items(c, overlay):
                if scene == name:
                    first = next(t for sc, t in overlay_items(c, overlay) if sc != name)["sceneItemTransform"]
                    c.set_scene_item_transform(scene, i["sceneItemId"], {k: first[k] for k in ("positionX", "positionY")})
    elif a == "remove" and v != "Phone":
        items = ingests.load()
        if any(x["name"] == v for x in items):
            ingests.save([x for x in items if x["name"] != v])
            c.remove_input(source_of(v))
            if v not in FIXED:
                c.remove_scene(v)
    elif a == "ingmute":
        c.set_input_mute(source_of(v), bool(cmd["on"]))
    elif a == "fix":
        c.trigger_media_input_action(source_of(v), "OBS_WEBSOCKET_MEDIA_INPUT_ACTION_RESTART")
    elif a == "deloverlay" and v in web_sources(c):
        # take it off every scene first: OBS keeps a source alive while any scene still holds it
        for scene, i in list(overlay_items(c, v)):
            c.remove_scene_item(scene, i["sceneItemId"])
        try:
            c.remove_input(v)
        except Exception:
            pass  # already gone with its last scene item
        for _ in range(20):  # OBS removes it a moment later
            if v not in web_sources(c):
                break
            time.sleep(0.1)
    elif a == "screen" and v in SCREENS:
        put_text(c, v, str(cmd.get("text", ""))[:200])
        name = SCREENS[v] + " image"
        if cmd.get("image"):
            head, data = cmd["image"].split(",", 1)
            ext = {"data:image/png;base64": "png", "data:image/jpeg;base64": "jpg"}.get(head)
            if not ext:
                raise ValueError("use a PNG or JPG picture")
            path = ingests.DATA / f"{SCREENS[v]}-{int(time.time())}.{ext}"
            path.write_bytes(base64.b64decode(data))
            item = put_source(c, v, name, "image_source", {"file": str(path)}, "OBS_BOUNDS_SCALE_INNER")
            if item is not None:
                c.set_scene_item_index(v, item, 0)  # behind the text
        elif cmd.get("noimage") and name in [x["inputName"] for x in c.get_input_list().inputs]:
            c.remove_input(name)
    elif a == "adddest":
        name, server, key, service, old = (str(cmd.get(k, "")).strip() for k in ("name", "server", "key", "service", "old"))
        all_dests = dests()
        current = next((d for d in all_dests if d["name"] == old), None)
        key = key or (current["key"] if current else "")  # editing with a blank key keeps the saved one
        if not (0 < len(name) <= 30 and name.replace(" ", "").replace("-", "").replace("_", "").isalnum()):
            raise ValueError("name: letters, numbers, spaces, - and _ only")
        if any(d["name"].lower() == name.lower() and d is not current for d in all_dests):
            raise ValueError("that name is already used")
        if not key or not server.startswith(("rtmp://", "rtmps://")):
            raise ValueError("need an rtmp:// or rtmps:// server and a stream key")
        kbps = str(cmd.get("kbps", "")).strip()
        if kbps and not (kbps.isdigit() and 500 <= int(kbps) <= 20000):
            raise ValueError("bitrate must be 500 to 20000 kbps, or blank")
        new = {"kbps": int(kbps or 0), "name": name, "service": service, "server": server, "key": key, "on": current["on"] if current else True}
        save_dests([new if d is current else d for d in all_dests] if current else all_dests + [new])
        errors.pop(old, None)
    elif a == "alert":
        url = str(v).strip()
        if url and not url.startswith("https://"):
            raise ValueError("use an https:// link")
        ALERT.write_text(url)
        notify("Alerts are working")
    elif a == "twlogin":
        client_id = str(v).strip()
        if not re.fullmatch(r"[a-z0-9]{20,40}", client_id):
            raise ValueError("paste the Client ID from dev.twitch.tv")
        twitch_login(client_id)
    elif a == "info":
        url, msg = str(cmd.get("url", "")).strip() or golive()["url"], str(cmd.get("msg", "")).strip()[:500]
        if url and not url.startswith("https://"):
            raise ValueError("use an https:// webhook link")
        GOLIVE.write_text(json.dumps({"url": url, "msg": msg}))
        if str(cmd.get("title", "")).strip():
            set_title(str(cmd["title"]).strip())
    elif a == "moveoverlay" and v in web_sources(c):
        if cmd.get("ingest") and cmd["ingest"] != "Several":
            assign_overlay(c, v, cmd["ingest"])
        place_overlay(c, v, cmd["box"])
    elif a == "twitch":
        channel = str(v).strip().rstrip("/").split("/")[-1].lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{2,25}", channel):
            raise ValueError("enter your Twitch channel name")
        TWITCH.write_text(channel)
        threading.Thread(target=pull_clips, daemon=True).start()
    elif a == "deltwitch":
        global pull_status
        TWITCH.unlink(missing_ok=True)
        pull_status = ""
        if cmd.get("files"):
            for f in CLIPS.glob("twitch-*"):
                f.unlink()
    elif a == "delclip" and v in clips():
        (CLIPS / v).unlink()
    elif a == "quality":
        res, fps, kbps = str(cmd.get("res")), str(cmd.get("fps")), str(cmd.get("kbps"))
        if res not in SIZES or fps not in ("30", "60") or not (kbps.isdigit() and 500 <= int(kbps) <= 20000):
            raise ValueError("bitrate must be 500 to 20000 kbps")
        if c.get_stream_status().output_active:
            raise ValueError("stop the stream before changing quality")
        QUALITY.write_text(json.dumps({"res": res, "fps": int(fps), "kbps": int(kbps)}))
        set_quality(c)
    elif a == "deldest":
        save_dests([d for d in dests() if d["name"] != v])
    elif a == "toggledest":
        save_dests([dict(d, on=not d["on"]) if d["name"] == v else d for d in dests()])
    elif a == "limits":
        set_limits(cmd.get("low"), cmd.get("offline"))
    elif a == "item":
        c.set_scene_item_enabled(cmd["scene"], v, cmd["on"])
    elif a == "mute":
        c.toggle_input_mute(v)
    elif a == "volume":
        c.set_input_volume(v, vol_db=float(cmd["db"]))
    elif a == "start":
        announce()
        c.start_stream()
    elif a == "stop":
        c.stop_stream()
    elif a == "overlay":
        if not str(v).strip().startswith("https://"):
            raise ValueError("paste an https:// link")
        add_overlay(c, str(v).strip(), str(cmd.get("ingest", "")))
    return state(c)

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name=apple-mobile-web-app-capable content=yes><meta name=apple-mobile-web-app-status-bar-style content=black><meta name=apple-mobile-web-app-title content="IRLDeck"><link rel=apple-touch-icon href=/icon.png><link rel=manifest href=/manifest.json><title>IRLDeck</title>
<style>*{box-sizing:border-box}body{font:15px system-ui;background:#14121c;color:#eceaf4;margin:0 0 56px}
header,footer{display:flex;gap:16px;padding:12px 16px;background:#201d2c}header span{margin-left:auto}
footer{padding-bottom:calc(12px + env(safe-area-inset-bottom))!important}footer button{margin:0 8px 0 0;padding:6px 18px}footer{align-items:center;flex-wrap:wrap;position:fixed;bottom:0;left:0;right:0;justify-content:center}
main{display:grid;gap:14px;padding:14px;grid-template-columns:repeat(6,1fr);align-items:start}
section{background:#2b2739;border-radius:10px;padding:12px;grid-column:span 2;min-width:0}.half{grid-column:span 3}
@media(max-width:800px){section,.half{grid-column:span 6}}
h4{margin:0 0 10px}button{font:inherit;padding:10px;margin:3px 2px;border:0;border-radius:6px;background:#5b4bc4;color:#fff;cursor:pointer}
.wide{display:block;width:100%}.on,.go{background:#218a5b}.stop{background:#b93f55}.fix{background:#a66a00}.off{background:#4a4658}
.tag{padding:2px 8px;border-radius:5px;background:#b93f55;font-size:13px}.tag.ok{background:#218a5b}
.view{position:relative;aspect-ratio:16/9;background:#000}.view img{width:100%;height:100%}.view div{position:absolute;inset:0;display:grid;place-items:center}
[hidden]{display:none!important}
details{background:#2b2739;border-radius:10px;padding:0 12px 12px;min-width:0}summary{display:flex;justify-content:space-between;align-items:center;padding:14px 0 2px;cursor:pointer;list-style:none;font-size:17px}
summary::-webkit-details-marker{display:none}summary span{transition:.2s}details[open] summary span{transform:rotate(180deg)}
#stage{position:relative;aspect-ratio:16/9;background:#000;overflow:hidden}#stage img{width:100%;height:100%}
#cbox{position:absolute;border:2px solid #5b4bc4;background:#5b4bc466;touch-action:none;cursor:move;display:grid;place-items:center}
.switch{display:inline-block;position:relative;width:48px;height:26px;margin:0 10px;vertical-align:middle}.switch input{position:absolute;inset:0;width:100%;height:100%;opacity:0;margin:0;z-index:1;cursor:pointer}
.switch span{position:absolute;inset:0;border-radius:13px;background:#4a4658}.switch span::after{content:"";position:absolute;top:3px;left:3px;width:20px;height:20px;border-radius:50%;background:#fff;transition:.2s}
.switch input:checked+span{background:#218a5b}.switch input:checked+span::after{left:25px}
dialog{width:min(420px,92vw);background:#2b2739;color:#eceaf4;border:1px solid #4a4658;border-radius:12px}dialog::backdrop{background:#000a}
dialog input,select{width:100%}select,input:not([type=range]){background:#14121c;color:#eceaf4;border:1px solid #4a4658;border-radius:6px;padding:10px;font:inherit}
.pick{display:inline-block;padding:10px;border-radius:6px;background:#5b4bc4;cursor:pointer}canvas{width:100%;aspect-ratio:16/9}small{display:block;word-break:break-all;color:#a9a4bd}input{width:100%}</style>
<header><b>IRLDeck</b><span id=load>Connecting...</span></header>
<main><section><h4>Stream <em id=live class=tag>Offline</em></h4><button class="wide go" id=start>Start</button><button class="wide stop" id=stop>Stop</button></section>
<section><h4>Ingest</h4><div id=ctl></div></section>
<section><h4>Scene</h4><div id=scenes></div></section>
<section class=half><h4 id=pv>Preview</h4><button id=pop>⛶ Pop out full OBS</button><div class=view><img id=img alt=""><video id=vid muted autoplay playsinline controls hidden style="position:absolute;inset:0;width:100%;height:100%"></video><div id=none>No preview yet</div></div></section>
<section class=half><h4>Ingest bitrate <small>past 60 sec</small></h4><button id=lim>Edit BRB limits</button><canvas id=graph width=480 height=270></canvas></section>
<section style="grid-column:span 6"><h4>Screens</h4><div id=screens></div></section>
<section style="grid-column:span 6"><h4>Destinations</h4><div id=dests></div><button id=newdest>+ Add destination</button></section>
<details style="grid-column:span 6"><summary><b>Settings</b><span>▾</span></summary><h4>OBS dock</h4><button id=dock>Copy dock link</button> <small>In your desktop OBS: Docks, Custom Browser Docks, paste it. Keep the link private.</small><h4>Stream quality</h4><select id=qres><option value=1080>1080p</option><option value=720>720p</option></select><select id=qfps><option value=30>30 fps</option><option value=60>60 fps</option></select>
<p>Bitrate (kbps)</p><input id=qkbps type=number min=500 max=20000><button id=qsave class=go>Save quality</button> <small id=qnote></small><h4>Preview</h4><label class=switch><input id=smooth type=checkbox><span></span></label> Smooth live video <small>Shows the raw feed, a few seconds behind, without overlays. Uses more data.</small>
<h4 style="margin-top:14px">BRB clips</h4><button id=tw>Get Twitch clips</button> <button id=twdel class=stop hidden>Remove channel</button> <small id=pull></small><div id=clips></div><label class=pick>Upload clip<input id=clip type=file accept="video/mp4,video/quicktime,.mkv" hidden></label> <small id=upmsg></small>
<h4 style="margin-top:14px">Stream title and go-live message</h4><button id=info>Edit stream info</button>
<h4 style="margin-top:14px">Overlays</h4><div id=ovs></div><button id=ov>+ Add overlay</button>
<h4 style="margin-top:14px">Phone alerts</h4><button id=alerts>Set up alerts</button></details>
<section class=half><h4>Ingest links</h4><div id=ing></div><button id=add>+ Add ingest</button></section>
<section class=half><h4>Audio and sources</h4><div id=audio></div><div id=items></div></section></main>
<footer><button id=priv class=stop>Privacy</button><span id=f1 class=tag>Stream offline</span><span id=f2 class=tag>Main ingest offline</span></footer>
<dialog id=dlg><h4 id=dt></h4><p>Message</p><input id=msg maxlength=200><p>Background picture</p><label class=pick>Choose picture<input id=pic type=file accept="image/png,image/jpeg" hidden></label> <small id=picked></small>
<p><button id=dsave class=go>Save</button><button id=dremove class=stop>Remove picture</button><button id=dcancel class=off>Cancel</button></p></dialog>
<dialog id=ldlg><h4>BRB limits (kbps)</h4><p>Low bitrate below</p><input id=low type=number><p>Offline below</p><input id=off type=number>
<p><button id=lsave class=go>Save</button><button id=lcancel class=off>Cancel</button></p></dialog>
<dialog id=ddlg><h4>Stream destination</h4><p>Service</p><select id=svc><option>Twitch</option><option>YouTube</option><option>Kick</option><option>Other</option></select>
<p>Name</p><input id=dname maxlength=30 placeholder="e.g. Main channel"><p>Server URL</p><input id=server><p>Stream key</p><input id=key type=password autocomplete=off>
<p>Bitrate for this platform (kbps)</p><input id=dkbps type=number placeholder="Blank = same as stream"><small>A custom bitrate re-encodes the video and uses more CPU.</small>
<p><button id=ssave class=go>Save</button><button id=scancel class=off>Cancel</button></p></dialog>
<dialog id=adlg><h4>Phone alerts</h4><p>ntfy link (https://ntfy.sh/your-secret-topic) or Discord webhook</p><input id=aurl type=password autocomplete=off placeholder="Leave blank to turn off">
<p><button id=asave class=go>Save and test</button><button id=acancel class=off>Cancel</button></p></dialog>
<dialog id=mdlg><h4>Drag to move, sliders to resize</h4><p>Show on ingest</p><select id=oing></select><div id=stage><img id=mimg alt=""><div id=cbox>Overlay</div></div>
<p>Width</p><input id=cw type=range min=100 max=1920><p>Height</p><input id=ch type=range min=100 max=1080>
<p><button id=msave class=go>Save</button><button id=mcancel class=off>Cancel</button></p></dialog>
<dialog id=idlg><h4>Stream info</h4><p>Twitch title</p><input id=title maxlength=140 placeholder="Leave blank to keep">
<p>Go-live message (posted to Discord when you tap Start)</p><input id=gmsg maxlength=500><input id=gurl type=password autocomplete=off placeholder="Discord webhook (blank keeps saved)">
<p id=twbox></p><div id=twset><small>One-time Twitch setup: register an app at dev.twitch.tv/console (client type Public), then paste its Client ID.</small><input id=cid autocomplete=off placeholder="Client ID"><button id=tlogin>Connect Twitch</button></div>
<p><button id=isave class=go>Save</button><button id=iclose class=off>Close</button></p></dialog>
<dialog id=ndlg><h4>Add overlay</h4><p>Show on ingest</p><select id=ning></select><p>Link</p><input id=nurl autocomplete=off placeholder="https://">
<p><button id=nsave class=go>Add</button><button id=ncancel class=off>Cancel</button></p></dialog>
<script>
const $=id=>document.getElementById(id)
let dockkey='',qfilled=false,playing='',hls=null,names=[],held=false,gmsg='',channel='',busy=false,drag=false,drawn='',hist=Array(60).fill(0)
const el=(p,tag,text,cls,fn)=>{let e=document.createElement(tag);e.textContent=text;if(cls)e.className=cls;e.onclick=fn;p.append(e);return e}
async function send(c){busy=true;try{let r=await fetch('/api',{method:'POST',headers:{'X-Kit':'1'},body:JSON.stringify(c)});let s=await r.json();if(s.error)$('load').textContent=s.error;else draw(s,!c.a)}catch(e){$('load').textContent='Server unreachable'}busy=false}
function copy(t,b){let a=el(document.body,'textarea',t);a.select();document.execCommand('copy');a.remove();b.textContent='Copied'}
function links(s){$('ing').replaceChildren();let h=s.host||location.hostname
for(let i of s.ingests){let box=el($('ing'),'div','');el(box,'p',i.name)
for(let [label,url] of [['SRT',`srt://${h}:8890?streamid=publish:${i.key}&pkt_size=1316`],['RTMP',`rtmp://${h}:1935/${i.key}`]]){let b=el(box,'button','Copy '+label,'',()=>copy(url,b))}}}
let lims={low:1200,offline:400},now='',back='IRL'
function graph(){let g=$('graph').getContext('2d'),max=Math.max(1600,lims.low,...hist)*1.1,y=v=>260-v/max*250
g.clearRect(0,0,480,270);g.font='12px system-ui';g.lineWidth=2
for(let [v,c,t] of [[lims.low,'#f0b429','Low'],[lims.offline,'#e5536b','Offline']]){g.strokeStyle=g.fillStyle=c;g.beginPath();g.moveTo(0,y(v));g.lineTo(480,y(v));g.stroke();g.fillText(t+' '+v,6,y(v)-4)}
g.strokeStyle=g.fillStyle='#fff';g.beginPath();hist.forEach((v,i)=>g[i?'lineTo':'moveTo'](i*480/59,y(v)));g.stroke();g.fillText(hist[59]+' kbps',410,14)}
function tag(e,on,yes,no){e.textContent=on?yes:no;e.className=on?'tag ok':'tag'}
function live(s){let v=$('vid'),on=$('smooth').checked
let name=s.scene=='Desktop'?'PC':s.ingests.some(i=>i.name==s.scene)?s.scene:'Phone',ing=s.ingests.find(i=>i.name==name)
let url=on&&ing&&ing.kbps>0?'/hls/'+s.hls+'/'+encodeURIComponent(name)+'/index.m3u8':''
v.hidden=!url;if(url==playing)return
playing=url;if(hls){hls.destroy();hls=null}v.removeAttribute('src');v.load();if(!url)return
if(v.canPlayType('application/vnd.apple.mpegurl')){v.src=url;v.play().catch(()=>{});return}
const go=()=>{if(playing!=url)return;hls=new Hls();hls.loadSource(url);hls.attachMedia(v)}
if(window.Hls)return go();let t=document.createElement('script');t.src='https://cdnjs.cloudflare.com/ajax/libs/hls.js/1.5.17/hls.min.js';t.onload=go;document.head.append(t)}
function draw(s,poll){live(s)
dockkey=s.dock
if(!qfilled){qfilled=true;$('qres').value=s.quality.res;$('qfps').value=s.quality.fps;$('qkbps').value=s.quality.kbps}
if(held)return
lims=s.limits;now=s.scene;if(now!='Privacy')back=now;$('priv').textContent=now=='Privacy'?'Back to '+back:'Privacy'
let main=s.scene=='Desktop'?'PC':s.ingests.some(i=>i.name==s.scene)?s.scene:'Phone',mk=(s.ingests.find(i=>i.name==main)||{kbps:0}).kbps
if(poll){hist.push(mk);hist.shift();graph()}
tag($('live'),s.live,'Live '+s.time,'Offline');tag($('f1'),s.live,'Stream live','Stream offline');tag($('f2'),mk>0,main+' ingest online',main+' ingest offline')
$('load').textContent='CPU '+s.cpu+'% · skipped '+s.dropped
$('pv').textContent=($('vid').hidden?'On screen: ':'Live feed · scene: ')+s.scene;$('none').hidden=!!s.img;$('img').hidden=!s.img;if(s.img)$('img').src=s.img
let k=JSON.stringify(s.ingests.map(i=>i.key));if(k!=drawn){drawn=k;links(s)}
texts=s.screens
$('dests').replaceChildren()
for(let d of s.dests){let row=el($('dests'),'div','');el(row,'span',d.service+' • '+d.name+(d.kbps?' • '+d.kbps+' kbps':'')+' ');el(row,'em',d.status,d.status=='sending'?'tag ok':'tag')
let sw=el(row,'label','','switch'),box=el(sw,'input','');box.type='checkbox';box.checked=d.on;box.onclick=null;box.onchange=()=>send({a:'toggledest',v:d.name});el(sw,'span','');el(row,'button','Edit','',()=>editDest(d));el(row,'button','Remove','stop',()=>{if(confirm('Remove '+d.name+'?'))send({a:'deldest',v:d.name})})
if(d.error)el(row,'small',d.error)}
$('alerts').textContent=s.alerts?'Alerts on (change)':'Set up alerts'
$('pull').textContent=s.pull;$('tw').textContent=s.channel?'Refresh clips from '+s.channel:'Get Twitch clips';channel=s.channel;$('twdel').hidden=!s.channel;names=s.ingests.map(i=>i.name)
$('clips').replaceChildren()
for(let n of s.clips){let row=el($('clips'),'div','');el(row,'span',n+' ');el(row,'button','Delete','stop',()=>{if(confirm('Delete '+n+'?'))send({a:'delclip',v:n})})}
$('ovs').replaceChildren()
for(let o of s.overlays){let row=el($('ovs'),'div','');el(row,'span',o.ingest+' • '+o.label+' ');el(row,'button','Move / resize','',()=>moveOverlay(o));el(row,'button','Delete','stop',()=>{if(confirm('Delete this overlay?'))send({a:'deloverlay',v:o.name})})}
gmsg=s.golivemsg;$('pop').hidden=!s.novnc;let t=s.twitch;$('twset').hidden=t.linked
$('twbox').replaceChildren();if(t.linked)$('twbox').textContent='Twitch connected';else if(t.code){let a=el($('twbox'),'a','Open Twitch and enter code '+t.code);a.href=t.url;a.target='_blank';a.style.color='#b9aaff'}
if(drag)return
for(let id of ['ctl','scenes','items','audio'])$(id).replaceChildren()
for(let i of s.ingests){let box=el($('ctl'),'div','');el(box,'span',i.name+' ');el(box,'em',i.kbps?i.kbps+' kbps':'Offline',i.kbps?'tag ok':'tag');el(box,'br','')
el(box,'button','Mute',i.muted?'off':'',()=>send({a:'ingmute',v:i.name,on:true}));el(box,'button','Unmute',i.muted?'':'off',()=>send({a:'ingmute',v:i.name,on:false}));el(box,'button','Fix','fix',()=>send({a:'fix',v:i.name}));el(box,'button','Show','',()=>send({a:'scene',v:i.name=='PC'?'Desktop':i.name=='Phone'?'IRL':i.name}))
if(i.name!='Phone')el(box,'button','Delete','stop',()=>{if(confirm('Delete '+i.name+'?'))send({a:'remove',v:i.name})})}
for(let n of s.scenes)if(n!='Scene')el($('scenes'),'button',n,n==s.scene?'wide on':'wide',()=>send({a:'scene',v:n}))
for(let [n,m,db] of s.audio){el($('audio'),'small',n+(m?' (muted)':''));let r=el($('audio'),'input','');r.type='range';r.min=-60;r.max=0;r.value=db;r.oninput=()=>drag=true;r.onchange=()=>{drag=false;send({a:'volume',v:n,db:r.value})}}
for(let [id,n,on] of s.items.filter(i=>!i[1].startsWith('Overlay ')))el($('items'),'button',n,on?'on':'off',()=>send({a:'item',v:id,on:!on,scene:s.scene}))}
$('start').onclick=()=>{if(confirm('Go live?'))send({a:'start'})}
$('stop').onclick=()=>{if(confirm('End the stream?'))send({a:'stop'})}
let editing='',texts={}
for(let n of ['IRL BRB','Privacy'])el($('screens'),'button','Edit '+n+' screen','',()=>{editing=n;$('dt').textContent=n+' screen';$('msg').value=texts[n]||'';$('pic').value='';$('picked').textContent='';$('dlg').showModal()})
const save=extra=>{send({a:'screen',v:editing,text:$('msg').value,...extra});$('dlg').close()}
$('dsave').onclick=()=>{let f=$('pic').files[0];if(!f)return save({});if(f.size>5e6){alert('Picture must be under 5 MB');return}
let r=new FileReader();r.onload=()=>save({image:r.result});r.readAsDataURL(f)}
$('dremove').onclick=()=>save({noimage:true})
$('pic').onchange=()=>$('picked').textContent=$('pic').files[0]?.name||''
$('dcancel').onclick=()=>$('dlg').close()
$('priv').onclick=()=>send({a:'scene',v:now=='Privacy'?back:'Privacy'})
$('lim').onclick=()=>{$('low').value=lims.low;$('off').value=lims.offline;$('ldlg').showModal()}
$('lsave').onclick=()=>{send({a:'limits',low:$('low').value,offline:$('off').value});$('ldlg').close()}
$('lcancel').onclick=()=>$('ldlg').close()
const URLS={Twitch:'rtmp://live.twitch.tv/app',YouTube:'rtmp://a.rtmp.youtube.com/live2'}
$('svc').onchange=()=>{$('server').value=URLS[$('svc').value]||'';if($('svc').value=='Kick')$('server').value='rtmps://fa723fc1b171.global-contribute.live-video.net:443/app';}
let oldName=''
function editDest(d){oldName=d?d.name:'';$('svc').value=d?d.service:'Twitch';$('svc').onchange();if(d)$('server').value=d.server;$('dname').value=oldName;$('dkbps').value=d&&d.kbps||'';$('key').value='';$('key').placeholder=d?'Leave blank to keep saved key':'';$('ddlg').showModal()}
$('newdest').onclick=()=>editDest()
$('ssave').onclick=()=>{send({a:'adddest',old:oldName,service:$('svc').value,name:$('dname').value||$('svc').value,server:$('server').value,key:$('key').value,kbps:$('dkbps').value});$('key').value='';$('ddlg').close()}
$('scancel').onclick=()=>$('ddlg').close()
$('tw').onclick=()=>{let n=prompt('Twitch channel name',channel);if(n)send({a:'twitch',v:n})}
let cb,grab
const show=()=>Object.assign($('cbox').style,{left:cb.x/19.2+'%',top:cb.y/10.8+'%',width:cb.w/19.2+'%',height:cb.h/10.8+'%'})
let moving=''
function moveOverlay(o){moving=o.name;fill('oing',o.ingest);cb={x:o.x,y:o.y,w:o.w,h:o.h};$('mimg').src=$('img').src;$('cw').value=cb.w;$('ch').value=cb.h;show();$('mdlg').showModal()}
$('cbox').onpointerdown=e=>{grab={px:e.clientX,py:e.clientY,x:cb.x,y:cb.y};$('cbox').setPointerCapture(e.pointerId)}
$('cbox').onpointermove=e=>{if(!grab)return;let k=1920/$('stage').clientWidth
cb.x=Math.round(Math.max(0,Math.min(1920-cb.w,grab.x+(e.clientX-grab.px)*k)));cb.y=Math.round(Math.max(0,Math.min(1080-cb.h,grab.y+(e.clientY-grab.py)*k)));show()}
$('cbox').onpointerup=$('cbox').onpointercancel=()=>grab=null
$('cw').oninput=$('ch').oninput=()=>{cb.w=+$('cw').value;cb.h=+$('ch').value;cb.x=Math.min(cb.x,1920-cb.w);cb.y=Math.min(cb.y,1080-cb.h);show()}
$('msave').onclick=()=>{send({a:'moveoverlay',v:moving,box:cb,ingest:$('oing').value});$('mdlg').close()}
$('mcancel').onclick=()=>$('mdlg').close()
$('info').onclick=()=>{$('title').value='';$('gurl').value='';$('gmsg').value=gmsg;$('idlg').showModal()}
$('isave').onclick=()=>{send({a:'info',title:$('title').value,msg:$('gmsg').value,url:$('gurl').value});$('idlg').close()}
$('iclose').onclick=()=>$('idlg').close()
$('tlogin').onclick=()=>send({a:'twlogin',v:$('cid').value})
$('alerts').onclick=()=>{$('aurl').value='';$('adlg').showModal()}
$('asave').onclick=()=>{send({a:'alert',v:$('aurl').value});$('adlg').close()}
$('acancel').onclick=()=>$('adlg').close()
$('clip').onchange=async()=>{let f=$('clip').files[0];if(!f)return;$('upmsg').textContent='Uploading...'
try{let r=await fetch('/clip?name='+encodeURIComponent(f.name),{method:'POST',headers:{'X-Kit':'1'},body:f});let j=await r.json();$('upmsg').textContent=j.error||'Uploaded'}catch(e){$('upmsg').textContent='Upload failed'}$('clip').value=''}
addEventListener('pointerdown',()=>held=true,true)
for(let ev of ['pointerup','pointercancel'])addEventListener(ev,()=>setTimeout(()=>held=false,350),true)
$('pop').onclick=()=>window.open('/obs/vnc.html?autoconnect=true&resize=scale&path=websockify','_blank')
try{$('smooth').checked=localStorage.getItem('smooth')=='1'}catch(e){}
$('smooth').onchange=()=>{try{localStorage.setItem('smooth',$('smooth').checked?'1':'0')}catch(e){};send({})}
$('qsave').onclick=async()=>{$('qnote').textContent='';await send({a:'quality',res:$('qres').value,fps:$('qfps').value,kbps:$('qkbps').value});qfilled=false;$('qnote').textContent=$('load').textContent.startsWith('OBS error')?$('load').textContent:'Saved'}
$('dock').onclick=()=>copy(location.origin+'/dock?k='+dockkey,$('dock'))
$('add').onclick=()=>{let n=prompt('Ingest name');if(n)send({a:'add',v:n})}
const fill=(sel,value)=>{$(sel).replaceChildren();for(let n of ['All',...names])el($(sel),'option',n).value=n
if(value&&value!='All'&&!names.includes(value))el($(sel),'option','Keep as is').value=value;$(sel).value=value||'Phone'}
$('ov').onclick=()=>{fill('ning');$('nurl').value='';$('ndlg').showModal()}
$('nsave').onclick=()=>{send({a:'overlay',v:$('nurl').value,ingest:$('ning').value});$('ndlg').close()}
$('ncancel').onclick=()=>$('ndlg').close()
$('twdel').onclick=()=>{if(!confirm('Stop fetching clips from '+channel+'?'))return;send({a:'deltwitch',files:confirm('Also delete the clips already downloaded? Cancel keeps them.')})}
send({});setInterval(()=>{if(!busy)send({})},1000)
</script>"""

def icon():  # 180x180: red dot on a dark tile, drawn here so there is no image file to ship
    rows = b"".join(b"\0" + b"".join(b"\xe5\x53\x6b" if (x - 90) ** 2 + (y - 90) ** 2 < 2500 else b"\x20\x1d\x2c"
                                     for x in range(180)) for y in range(180))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 180, 180, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

MANIFEST = json.dumps({"name": "IRLDeck", "short_name": "IRLDeck", "start_url": "/", "display": "standalone",
                       "background_color": "#14121c", "theme_color": "#201d2c",
                       "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"}]})

NOVNC = pathlib.Path("/usr/share/novnc")
OBS_TOKEN = secrets.token_hex(16)  # lets the OBS screen's websocket through; phones don't send the password on those

HLS_TOKEN = secrets.token_hex(16)  # video players don't send the password, so the address carries this
hls_http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

DOCK_KEY = ingests.DATA / "dock.txt"

def dock_key():
    """A separate key for the OBS dock: it can only list ingests and switch between them."""
    if not DOCK_KEY.exists():
        DOCK_KEY.write_text(secrets.token_urlsafe(18))
    return DOCK_KEY.read_text().strip()

def dock_state(cmd):
    c = client()
    scene_of = lambda name: FIXED.get(name, name)
    items = ingests.load()
    if cmd.get("show") in [i["name"] for i in items]:
        c.set_current_program_scene(scene_of(cmd["show"]))
    now = c.get_current_program_scene().current_program_scene_name
    out = []
    for i in items:
        try:
            ready = json.load(urllib.request.urlopen("http://127.0.0.1:9997/v3/paths/get/" + i["key"], timeout=1))["ready"]
        except Exception:
            ready = False
        on = now == scene_of(i["name"]) or (i["name"] == "Phone" and now == "IRL Low")
        out.append({"name": i["name"], "ready": ready, "on": on})
    return {"ingests": out}

DOCK = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Ingests</title>
<style>body{margin:0;padding:8px;background:#14121c;color:#eceaf4;font:14px system-ui}
button{display:flex;align-items:center;gap:8px;width:100%;margin:0 0 6px;padding:10px;font:inherit;color:#fff;background:#2b2739;border:2px solid transparent;border-radius:6px;cursor:pointer}
.on{background:#218a5b;border-color:#5fd39a}i{width:9px;height:9px;border-radius:50%;background:#b93f55}i.up{background:#5fd39a;box-shadow:0 0 0 2px #14121c}small{margin-left:auto;opacity:.7}</style>
<div id=list>Connecting...</div>
<script>
const key=new URLSearchParams(location.search).get('k'),list=document.getElementById('list')
let last=''
async function send(body){try{let r=await fetch('/dock-api',{method:'POST',headers:{'X-Dock':key},body:JSON.stringify(body)});let s=await r.json()
let now=JSON.stringify(s);if(now==last)return;last=now;list.replaceChildren()
for(let i of s.ingests){let b=document.createElement('button');b.className=i.on?'on':'';let d=document.createElement('i');d.className=i.ready?'up':''
let t=document.createElement('small');t.textContent=i.ready?'online':'offline';b.append(d,i.name,t);b.onclick=()=>send({show:i.name});list.append(b)}}
catch(e){last='';list.textContent='Toolkit unreachable'}}
send({});setInterval(()=>send({}),1500)
</script>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, code, body, extra=()):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body.encode())
    def ok(self):
        want = "Basic " + base64.b64encode(f"me:{CFG['dash_password']}".encode()).decode()
        if hmac.compare_digest(self.headers.get("Authorization", "").encode(), want.encode()):
            return True
        self.reply(401, "Login", [("WWW-Authenticate", 'Basic realm="IRLDeck"')])
    def upload(self):
        name = re.sub(r"[^A-Za-z0-9._-]", "_", urllib.parse.unquote(self.path.split("name=", 1)[-1]))[-60:]
        left = int(self.headers.get("Content-Length", 0))
        if not name.lower().endswith((".mp4", ".mov", ".mkv")) or not 0 < left <= 500_000_000:
            self.close_connection = True
            return self.reply(200, json.dumps({"error": "use an MP4, MOV or MKV under 500 MB"}))
        CLIPS.mkdir(parents=True, exist_ok=True)
        part = CLIPS / (name + ".part")
        with open(part, "wb") as f:
            while left:
                data = self.rfile.read(min(left, 1 << 20))
                if not data:
                    part.unlink()
                    return
                f.write(data)
                left -= len(data)
        part.rename(CLIPS / name.lstrip("."))
        self.reply(200, "{}")
    def obs_screen(self):
        """Full OBS screen: the viewer files, and a pipe to websockify, both behind the dashboard login."""
        if self.path.startswith("/websockify"):
            origin = self.headers.get("Origin")
            if f"obs={OBS_TOKEN}" not in self.headers.get("Cookie", "") or (
                    origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host")):
                return self.send_error(403)
            self.close_connection = True
            with socket.create_connection(("127.0.0.1", 6080), timeout=10) as up:
                head = f"GET /websockify HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in self.headers.items()
                        if k.lower() not in ("authorization", "cookie")) + "\r\n"
                up.sendall(head.encode("latin-1"))
                up.settimeout(None)
                me = self.connection
                me.settimeout(None)
                other = {me: up, up: me}
                while True:
                    for src in select.select([me, up], [], [])[0]:
                        data = src.recv(65536)
                        if not data:
                            return
                        other[src].sendall(data)
        if not self.ok():
            return
        f = (NOVNC / urllib.parse.urlparse(self.path).path[len("/obs/"):]).resolve()
        if NOVNC.resolve() not in f.parents or not f.is_file():
            # some packaged files are links that point outside the folder
            f = NOVNC / urllib.parse.urlparse(self.path).path[len("/obs/"):]
            if ".." in f.parts or not f.is_file():
                return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        self.send_header("Set-Cookie", f"obs={OBS_TOKEN}; Path=/; HttpOnly; SameSite=Strict")
        self.end_headers()
        self.wfile.write(f.read_bytes())
    def video(self):
        """Live preview: pass MediaMTX's HLS through, without showing the ingest key."""
        parts = urllib.parse.urlparse(self.path).path.split("/")  # "", hls, token, ingest name, file
        if len(parts) != 5 or not hmac.compare_digest(parts[2], HLS_TOKEN) or not re.fullmatch(r"[\w.-]+", parts[4]):
            return self.send_error(403)
        name = urllib.parse.unquote(parts[3])
        key = next((i["key"] for i in ingests.load() if i["name"] == name), None)
        if not key:
            return self.send_error(404)
        query = urllib.parse.urlparse(self.path).query
        try:
            with hls_http.open(f"http://127.0.0.1:8888/{key}/{parts[4]}" + ("?" + query if query else ""), timeout=10) as r:
                data, kind = r.read(), r.headers.get("Content-Type", "application/octet-stream")
        except Exception:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if self.path.startswith("/dock?"):
            given = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("k", [""])[0]
            if not hmac.compare_digest(given.encode(), dock_key().encode()):
                return self.send_error(403)
            return self.reply(200, DOCK, [("Cache-Control", "no-store")])
        if self.path.startswith("/hls/"):
            return self.video()
        if self.path.startswith(("/obs/", "/websockify")):
            return self.obs_screen()
        if self.path in ("/icon.png", "/manifest.json"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png" if self.path.endswith("png") else "application/manifest+json")
            self.end_headers()
            self.wfile.write(icon() if self.path.endswith("png") else MANIFEST.encode())
        elif self.ok():
            self.reply(200, PAGE)
    def do_POST(self):
        if self.path == "/dock-api":
            if not hmac.compare_digest(self.headers.get("X-Dock", "").encode(), dock_key().encode()):
                return self.send_error(403)
            try:
                cmd = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 1000)) or "{}")
                return self.reply(200, json.dumps(dock_state(cmd)))
            except Exception:
                return self.send_error(500)
        if self.ok() and self.headers.get("X-Kit"):
            if self.path.startswith("/clip?"):
                return self.upload()
            try:
                cmd = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 8_000_000)) or "{}")
                out = act(cmd)
            except Exception as e:
                out = {"error": f"OBS error: {e}"}
            self.reply(200, json.dumps(out))

if __name__ == "__main__":
    for attempt in range(60):  # OBS takes a while to boot
        try:
            make_scenes(client())
            break
        except Exception as e:
            print("Waiting for OBS:", e, flush=True)
            time.sleep(2)
    else:
        raise SystemExit("OBS never answered")
    threading.Thread(target=pull_clips, daemon=True).start()  # fresh clips at each start
    threading.Thread(target=relay, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    print("Dashboard on port 8787, user: me", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8787), H).serve_forever()
