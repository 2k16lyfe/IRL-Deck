import json, os, pathlib, secrets
R = pathlib.Path(__file__).parent
DATA = pathlib.Path(os.environ.get("DATA", "/data"))
FILE = DATA / "ingests.json"

def new(name):
    return {"name": name, "key": "live/" + secrets.token_hex(8)}

def out_path():
    f = DATA / "out.txt"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_hex(12))
    return "out/" + f.read_text()

def load():
    if not FILE.exists():
        save([new("PC"), new("Phone")])
    return json.loads(FILE.read_text())

def save(items):
    DATA.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(items, indent=1))
    paths = "".join(f"  {k}:\n" for k in [i["key"] for i in items] + [out_path()])
    # MediaMTX reloads this file on its own; only listed paths can be published to
    (R / "mediamtx.yml").write_text("api: yes\napiAddress: 127.0.0.1:9997\nrtsp: no\nhls: yes\nhlsAddress: 127.0.0.1:8888\nhlsVariant: mpegts\nhlsSegmentDuration: 1s\nhlsSegmentCount: 7\nhlsAlwaysRemux: yes\nwebrtc: no\nmoq: no\n"
        "rtmp: yes\nrtmpAddress: :1935\nsrt: yes\nsrtAddress: :8890\npaths:\n" + paths)
