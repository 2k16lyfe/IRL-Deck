import configparser, subprocess, json, os, pathlib, secrets
import ingests
R = pathlib.Path(__file__).parent
pw = secrets.token_hex(12)
dash = os.environ.get("DASH_PASSWORD", "")
if len(dash) < 10 or dash.startswith("change_me"):
    raise SystemExit("Set DASH_PASSWORD in .env to your own password, at least 10 characters.")
def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
items = ingests.load(); ingests.save(items)
put(R/"settings.json", json.dumps({"obs_password": pw, "dash_password": os.environ["DASH_PASSWORD"],
    "stream_key": os.environ.get("STREAM_KEY", ""), "rtmp_url": os.environ.get("RTMP_URL", "rtmp://live.twitch.tv/app"),
    "host": os.environ.get("PC_IP", "")}))
n = json.loads((R/"noalbs.template.json").read_text())
n["software"]["password"] = pw
port = int(os.environ.get("OBS_PORT", 4455))
n["software"]["port"] = port
phone = next(i for i in items if i["name"] == "Phone")
n["switcher"]["streamServers"][0]["streamServer"]["statsUrl"] = "http://127.0.0.1:9997/v3/paths/get/" + phone["key"]
saved = ingests.DATA / "limits.json"
if saved.exists():
    n["switcher"]["triggers"].update(json.loads(saved.read_text()))
put(R/"noalbs"/"config.json", json.dumps(n, indent=1))
obs = pathlib.Path(os.environ.get("OBS_CONFIG") or pathlib.Path(os.environ["HOME"])/".config/obs-studio")
old = obs/"global.ini"  # older versions wrote this; OBS 32 then hangs on a popup at every restart
if old.exists() and "LastVersion=503316480" in old.read_text():
    old.unlink()
if not (obs/"user.ini").exists():  # skips OBS's first-run wizard, which blocks going live on a fresh install
    put(obs/"user.ini", "[General]\nFirstRun=true\n")
# Web overlays draw as a blank white box with browser hardware acceleration on a virtual screen
ini = configparser.ConfigParser(interpolation=None)
ini.optionxform = str
ini.read(obs/"global.ini", encoding="utf-8-sig")
if not ini.has_section("General"):
    ini.add_section("General")
ini["General"].setdefault("LastVersion", "536936450")  # OBS 32.1.2, so it doesn't try to migrate old settings
ini["General"]["BrowserHWAccel"] = "true" if os.name == "nt" else "false"
with open(obs/"global.ini", "w") as f:
    ini.write(f, space_around_delimiters=False)
def gpu_encoder():
    """The graphics card's H.264 encoder on Windows; None means encode on the CPU."""
    if os.environ.get("ENCODER"):  # set ENCODER=cpu in .env to turn the graphics card off
        return None if os.environ["ENCODER"] == "cpu" else os.environ["ENCODER"]
    if os.name != "nt":
        return None
    cards = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
        capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout.lower()
    for word, encoder in (("nvidia", "obs_nvenc_h264_tex"), ("radeon", "h264_texture_amf"), ("intel", "obs_qsv11_v2")):
        if word in cards:
            return encoder

encoder = gpu_encoder()
print("Video encoder:", encoder or "CPU (x264)")
if encoder:
    profile = obs/"basic"/"profiles"/"Untitled"
    ini = configparser.ConfigParser(interpolation=None)
    ini.optionxform = str
    ini.read(profile/"basic.ini", encoding="utf-8-sig")
    for section, key, value in (("General", "Name", "Untitled"), ("Output", "Mode", "Advanced"), ("AdvOut", "Encoder", encoder)):
        if not ini.has_section(section):
            ini.add_section(section)
        ini[section][key] = value
    profile.mkdir(parents=True, exist_ok=True)
    with open(profile/"basic.ini", "w", encoding="utf-8") as f:
        ini.write(f, space_around_delimiters=False)
    q = {"kbps": 6000}
    if (ingests.DATA/"quality.json").exists():
        q.update(json.loads((ingests.DATA/"quality.json").read_text()))
    put(profile/"streamEncoder.json", json.dumps({"rate_control": "CBR", "bitrate": q["kbps"], "keyint_sec": 2}))
put(obs/"plugin_config/obs-websocket/config.json", json.dumps({"first_load": False, "server_enabled": True, "server_port": port, "auth_required": True, "server_password": pw, "alerts_enabled": False}))
