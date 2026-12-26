import json, os, pathlib, secrets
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
phone = next(i for i in items if i["name"] == "Phone")
n["switcher"]["streamServers"][0]["streamServer"]["statsUrl"] = "http://127.0.0.1:9997/v3/paths/get/" + phone["key"]
saved = ingests.DATA / "limits.json"
if saved.exists():
    n["switcher"]["triggers"].update(json.loads(saved.read_text()))
put(R/"noalbs"/"config.json", json.dumps(n, indent=1))
obs = pathlib.Path(os.environ["HOME"])/".config/obs-studio"
old = obs/"global.ini"  # older versions wrote this; OBS 32 then hangs on a popup at every restart
if old.exists() and "LastVersion=503316480" in old.read_text():
    old.unlink()
if not (obs/"user.ini").exists():  # skips OBS's first-run wizard, which blocks going live on a fresh install
    put(obs/"user.ini", "[General]\nFirstRun=true\n")
put(obs/"plugin_config/obs-websocket/config.json", json.dumps({"first_load": False, "server_enabled": True, "server_port": 4455, "auth_required": True, "server_password": pw, "alerts_enabled": False}))
