import base64, hmac, json, os, subprocess, threading, pathlib, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import obsws_python as obs
import ingests

ROOT = pathlib.Path(__file__).parent
CFG = json.loads((ROOT / "settings.json").read_text(encoding="utf-8-sig"))

def client():
    return obs.ReqClient(host="localhost", port=4455, password=CFG["obs_password"], timeout=5)

FIXED = {"PC": "Desktop", "Phone": "IRL"}
SCENES = ("Desktop", "IRL", "IRL Low", "IRL BRB", "Privacy")

def add_source(c, ing):
    name, scene = ing["name"], FIXED.get(ing["name"], ing["name"])
    source = name if name in FIXED else name + " video"  # OBS: scenes and sources share names
    v = c.get_video_settings()
    fit = {"boundsType": "OBS_BOUNDS_SCALE_INNER", "boundsWidth": v.base_width, "boundsHeight": v.base_height}
    cfg = {"is_local_file": False, "input": f"srt://127.0.0.1:8890?streamid=read:{ing['key']}",
           "input_format": "mpegts", "reconnect_delay_sec": 2, "restart_on_activate": False,
           "close_when_inactive": False, "clear_on_media_end": True}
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

def set_quality(c):
    if c.get_stream_status().output_active:
        return  # OBS can't change resolution while live
    c.set_video_settings(numerator=30, denominator=1, base_width=1920, base_height=1080, out_width=1920, out_height=1080)
    c.set_profile_parameter("SimpleOutput", "VBitrate", "6000")
    c.set_profile_parameter("SimpleOutput", "UseAdvanced", "true")
    c.set_profile_parameter("SimpleOutput", "x264Settings", "keyint=60")  # keyframe every 2 s at 30 fps
    for scene in [x["sceneName"] for x in c.get_scene_list().scenes]:
        for i in c.get_scene_item_list(scene).scene_items:
            if i["sourceName"].startswith("Overlay "):
                c.set_input_settings(i["sourceName"], {"width": 1920, "height": 1080}, True)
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
        {"text": text, "font": {"face": "DejaVu Sans", "size": 96, "style": "Bold"}}, "OBS_BOUNDS_MAX_ONLY")

def screen_texts(c):
    out = {}
    for scene, short in SCREENS.items():
        try:
            out[scene] = c.get_input_settings(short + " text").input_settings.get("text", "")
        except Exception:
            out[scene] = ""
    return out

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
            want = {d["name"]: target(d) for d in dests() if d["on"]} if ready else {}
            for name, (p, url, _) in list(procs.items()):
                if want.get(name) != url or p.poll() is not None:
                    if p.poll() is not None:
                        errors[name] = why_failed(name, url)
                        print("Destination", name, "stopped:", errors[name], flush=True)
                    p.kill()
                    p.wait()
                    del procs[name]
            for name, url in want.items():
                if name not in procs:
                    with open(ingests.DATA / f"relay-{name}.log", "w") as log:
                        p = subprocess.Popen(["ffmpeg", "-nostats", "-loglevel", "error", "-i", "rtmp://127.0.0.1:1935/" + path,
                                              "-c", "copy", "-f", "flv", url], stderr=log)
                    procs[name] = (p, url, time.monotonic())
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
        out.append({"name": d["name"], "service": service_of(d), "server": d["server"], "on": d["on"], "status": "off" if not d["on"] else "sending" if ok else "not sending",
                    "error": "" if ok or not d["on"] else errors.get(d["name"], "")})
    return out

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
            if scene == "IRL BRB":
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
            was_scene, was_ready = scene, ready
        except Exception as e:
            print("Auto fix skipped:", e, flush=True)

def make_scenes(c):
    have = [s["sceneName"] for s in c.get_scene_list().scenes]
    for name in SCENES:
        if name not in have:
            c.create_scene(name)
    for ing in ingests.load():
        add_source(c, ing)
    if not c.get_scene_item_list("IRL BRB").scene_items:  # never overwrites your own BRB screen
        put_text(c, "IRL BRB", "Connection dropped, please wait")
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
        return c.get_source_screenshot(scene, "jpg", 480, 270, 50).image_data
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
            "dropped": st.output_skipped_frames, "cpu": round(c.get_stats().cpu_usage), "dests": dest_state(), "limits": limits(), "screens": screen_texts(c), "ingests": ing, "host": CFG["host"], "kbps": next(i["kbps"] for i in ing if i["name"] == "Phone"),
            "scenes": [x["sceneName"] for x in c.get_scene_list().scenes][::-1],
            "items": [[x["sceneItemId"], x["sourceName"], x["sceneItemEnabled"]]
                      for x in c.get_scene_item_list(scene).scene_items],
            "audio": audio,
            "img": preview(c, scene)}

def act(cmd):
    c, a, v = client(), cmd.get("a"), cmd.get("v")
    if a == "scene":
        c.set_current_program_scene(v)
    elif a == "add":
        name, items = str(v).strip(), ingests.load()
        used = [x["sceneName"] for x in c.get_scene_list().scenes] + [x["inputName"] for x in c.get_input_list().inputs]
        if not (0 < len(name) <= 20 and name.replace(" ", "").isalnum()) or name.lower() in [u.lower() for u in used]:
            raise ValueError("use a new name, letters and numbers only")
        ing = ingests.new(name)
        ingests.save(items + [ing])
        add_source(c, ing)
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
    elif a == "deloverlay" and str(v).startswith("Overlay "):
        c.remove_input(v)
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
        new = {"name": name, "service": service, "server": server, "key": key, "on": current["on"] if current else True}
        save_dests([new if d is current else d for d in all_dests] if current else all_dests + [new])
        errors.pop(old, None)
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
        c.start_stream()
    elif a == "stop":
        c.stop_stream()
    elif a == "overlay" and str(v).startswith("https://"):
        scene = c.get_current_program_scene().current_program_scene_name
        c.create_input(scene, f"Overlay {int(time.time())}", "browser_source",
                       {"url": v, "width": 1920, "height": 1080}, True)
    return state(c)

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>IRLDeck</title>
<style>*{box-sizing:border-box}body{font:15px system-ui;background:#14121c;color:#eceaf4;margin:0 0 56px}
header,footer{display:flex;gap:16px;padding:12px 16px;background:#201d2c}header span{margin-left:auto}
footer button{margin:0 8px 0 0;padding:6px 18px}footer{align-items:center;flex-wrap:wrap;position:fixed;bottom:0;left:0;right:0;justify-content:center}
main{display:grid;gap:14px;padding:14px;grid-template-columns:repeat(6,1fr);align-items:start}
section{background:#2b2739;border-radius:10px;padding:12px;grid-column:span 2;min-width:0}.half{grid-column:span 3}
@media(max-width:800px){section,.half{grid-column:span 6}}
h4{margin:0 0 10px}button{font:inherit;padding:10px;margin:3px 2px;border:0;border-radius:6px;background:#5b4bc4;color:#fff;cursor:pointer}
.wide{display:block;width:100%}.on,.go{background:#218a5b}.stop{background:#b93f55}.fix{background:#a66a00}.off{background:#4a4658}
.tag{padding:2px 8px;border-radius:5px;background:#b93f55;font-size:13px}.tag.ok{background:#218a5b}
.view{position:relative;aspect-ratio:16/9;background:#000}.view img{width:100%;height:100%}.view div{position:absolute;inset:0;display:grid;place-items:center}
[hidden]{display:none!important}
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
<section class=half><h4 id=pv>Preview</h4><div class=view><img id=img alt=""><div id=none>No preview yet</div></div></section>
<section class=half><h4>Ingest bitrate <small>past 60 sec</small></h4><button id=lim>Edit BRB limits</button><canvas id=graph width=480 height=270></canvas></section>
<section style="grid-column:span 6"><h4>Screens</h4><div id=screens></div></section>
<section style="grid-column:span 6"><h4>Destinations</h4><div id=dests></div><button id=newdest>+ Add destination</button></section>
<section class=half><h4>Ingest links</h4><div id=ing></div><button id=add>+ Add ingest</button></section>
<section class=half><h4>Audio and sources</h4><div id=audio></div><div id=items></div><button id=ov>Add overlay</button></section></main>
<footer><button id=priv class=stop>Privacy</button><span id=f1 class=tag>Stream offline</span><span id=f2 class=tag>Main ingest offline</span></footer>
<dialog id=dlg><h4 id=dt></h4><p>Message</p><input id=msg maxlength=200><p>Background picture</p><label class=pick>Choose picture<input id=pic type=file accept="image/png,image/jpeg" hidden></label> <small id=picked></small>
<p><button id=dsave class=go>Save</button><button id=dremove class=stop>Remove picture</button><button id=dcancel class=off>Cancel</button></p></dialog>
<dialog id=ldlg><h4>BRB limits (kbps)</h4><p>Low bitrate below</p><input id=low type=number><p>Offline below</p><input id=off type=number>
<p><button id=lsave class=go>Save</button><button id=lcancel class=off>Cancel</button></p></dialog>
<dialog id=ddlg><h4>Stream destination</h4><p>Service</p><select id=svc><option>Twitch</option><option>YouTube</option><option>Kick</option><option>Other</option></select>
<p>Name</p><input id=dname maxlength=30 placeholder="e.g. Main channel"><p>Server URL</p><input id=server><p>Stream key</p><input id=key type=password autocomplete=off>
<p><button id=ssave class=go>Save</button><button id=scancel class=off>Cancel</button></p></dialog>
<script>
const $=id=>document.getElementById(id)
let busy=false,drag=false,drawn='',hist=Array(60).fill(0)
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
function draw(s,poll){lims=s.limits;now=s.scene;if(now!='Privacy')back=now;$('priv').textContent=now=='Privacy'?'Back to '+back:'Privacy'
if(poll){hist.push(s.kbps);hist.shift();graph()}
tag($('live'),s.live,'Live '+s.time,'Offline');tag($('f1'),s.live,'Stream live','Stream offline');tag($('f2'),s.kbps>0,'Main ingest online','Main ingest offline')
$('load').textContent='CPU '+s.cpu+'% · skipped '+s.dropped
$('pv').textContent='On screen: '+s.scene;$('none').hidden=!!s.img;$('img').hidden=!s.img;if(s.img)$('img').src=s.img
let k=JSON.stringify(s.ingests.map(i=>i.key));if(k!=drawn){drawn=k;links(s)}
texts=s.screens
$('dests').replaceChildren()
for(let d of s.dests){let row=el($('dests'),'div','');el(row,'span',d.service+' • '+d.name+' ');el(row,'em',d.status,d.status=='sending'?'tag ok':'tag')
let sw=el(row,'label','','switch'),box=el(sw,'input','');box.type='checkbox';box.checked=d.on;box.onclick=null;box.onchange=()=>send({a:'toggledest',v:d.name});el(sw,'span','');el(row,'button','Edit','',()=>editDest(d));el(row,'button','Remove','stop',()=>{if(confirm('Remove '+d.name+'?'))send({a:'deldest',v:d.name})})
if(d.error)el(row,'small',d.error)}
if(drag)return
for(let id of ['ctl','scenes','items','audio'])$(id).replaceChildren()
for(let i of s.ingests){let box=el($('ctl'),'div','');el(box,'span',i.name+' ');el(box,'em',i.kbps?i.kbps+' kbps':'Offline',i.kbps?'tag ok':'tag');el(box,'br','')
el(box,'button','Mute',i.muted?'off':'',()=>send({a:'ingmute',v:i.name,on:true}));el(box,'button','Unmute',i.muted?'':'off',()=>send({a:'ingmute',v:i.name,on:false}));el(box,'button','Fix','fix',()=>send({a:'fix',v:i.name}));el(box,'button','Show','',()=>send({a:'scene',v:i.name=='PC'?'Desktop':i.name=='Phone'?'IRL':i.name}))
if(i.name!='Phone')el(box,'button','Delete','stop',()=>{if(confirm('Delete '+i.name+'?'))send({a:'remove',v:i.name})})}
for(let n of s.scenes)if(n!='Scene')el($('scenes'),'button',n,n==s.scene?'wide on':'wide',()=>send({a:'scene',v:n}))
for(let [n,m,db] of s.audio){el($('audio'),'small',n+(m?' (muted)':''));let r=el($('audio'),'input','');r.type='range';r.min=-60;r.max=0;r.value=db;r.oninput=()=>drag=true;r.onchange=()=>{drag=false;send({a:'volume',v:n,db:r.value})}}
for(let [id,n,on] of s.items)el($('items'),'button',n,on?'on':'off',()=>send({a:'item',v:id,on:!on,scene:s.scene}))
for(let [id,n] of s.items)if(n.startsWith('Overlay '))el($('items'),'button','Delete '+n,'stop',()=>{if(confirm('Delete '+n+'?'))send({a:'deloverlay',v:n})})}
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
function editDest(d){oldName=d?d.name:'';$('svc').value=d?d.service:'Twitch';$('svc').onchange();if(d)$('server').value=d.server;$('dname').value=oldName;$('key').value='';$('key').placeholder=d?'Leave blank to keep saved key':'';$('ddlg').showModal()}
$('newdest').onclick=()=>editDest()
$('ssave').onclick=()=>{send({a:'adddest',old:oldName,service:$('svc').value,name:$('dname').value||$('svc').value,server:$('server').value,key:$('key').value});$('key').value='';$('ddlg').close()}
$('scancel').onclick=()=>$('ddlg').close()
$('add').onclick=()=>{let n=prompt('Ingest name');if(n)send({a:'add',v:n})}
$('ov').onclick=()=>{let u=prompt('Overlay URL (https://)');if(u)send({a:'overlay',v:u})}
send({});setInterval(()=>{if(!busy)send({})},1000)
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
    def do_GET(self):
        if self.ok():
            self.reply(200, PAGE)
    def do_POST(self):
        if self.ok() and self.headers.get("X-Kit"):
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
    threading.Thread(target=relay, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    print("Dashboard on port 8787, user: me", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8787), H).serve_forever()
