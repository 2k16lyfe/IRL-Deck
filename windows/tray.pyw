"""IRLDeck in the Windows tray: start and stop the server, open the dashboard."""
import json, ctypes, ctypes.wintypes as wt, winreg, os, pathlib, shutil, subprocess, sys, threading, time, webbrowser
import pystray
from PIL import Image, ImageDraw

APP = pathlib.Path(__file__).parent
BIN, OBS, DATA, LOGS = APP/"bin", APP/"obs", APP/"data", APP/"logs"
NOWIN = subprocess.CREATE_NO_WINDOW
PY = str(pathlib.Path(sys.executable).with_name("python.exe"))
procs, running, lock = {}, False, threading.Lock()

def environment():
    env = dict(os.environ, DATA=str(DATA), OBS_CONFIG=str(OBS/"config"/"obs-studio"), OBS_PORT="4466",
               PYTHONUTF8="1", PYTHONUNBUFFERED="1", PATH=f"{BIN};{APP/'venv'/'Scripts'};{os.environ['PATH']}")
    for line in (APP/".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env

PARTS = {  # name: (command, folder)
    "mediamtx": ([str(BIN/"mediamtx.exe"), str(APP/"mediamtx.yml")], APP),
    "obs": ([str(OBS/"bin"/"64bit"/"irldeck-obs.exe"), "--portable", "--multi", "--minimize-to-tray"], OBS/"bin"/"64bit"),
    "toolkit": ([PY, str(APP/"toolkit.py")], APP),
    "noalbs": ([str(BIN/"noalbs.exe")], APP/"noalbs"),
}

def launch(name):
    cmd, folder = PARTS[name]
    with open(LOGS/f"{name}.log", "a") as log:
        procs[name] = subprocess.Popen(cmd, cwd=folder, env=environment(), stdout=log, stderr=log, creationflags=NOWIN)

def start(icon=None, item=None):
    global running
    with lock:
        if running:
            return
        LOGS.mkdir(exist_ok=True)
        subprocess.run([PY, str(APP/"configure.py")], cwd=APP, env=environment(), check=True, creationflags=NOWIN)
        shutil.rmtree(OBS/"config"/"obs-studio"/".sentinel", ignore_errors=True)  # no safe-mode popup
        for name in PARTS:
            launch(name)
        running = True
    refresh()

def stop(icon=None, item=None):
    global running
    with lock:
        running = False
        for p in procs.values():
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, creationflags=NOWIN)
        procs.clear()
    refresh()

def watch():
    while True:
        time.sleep(5)
        with lock:
            if running:
                for name, p in list(procs.items()):
                    if p.poll() is not None:
                        launch(name)

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

def exe_of(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)  # query limited information
    if not handle:
        return ""
    buf, size = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
    ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
    kernel32.CloseHandle(handle)
    return buf.value if ok else ""

def my_obs_windows():
    """Main windows of the person's own OBS, never the toolkit's."""
    found = []
    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def each(hwnd, _):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        exe = exe_of(pid.value).lower()
        if exe.endswith("\\obs64.exe") and not exe.startswith(str(OBS).lower()) and title.value.startswith("OBS "):
            found.append(hwnd)
        return True
    user32.EnumWindows(each, 0)
    return found

def installed_obs():
    try:
        folder = winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OBS Studio")
    except OSError:
        folder = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "obs-studio")
    return pathlib.Path(folder)/"bin"/"64bit"/"obs64.exe"

def open_my_obs(icon=None, item=None):
    windows = my_obs_windows()
    for hwnd in windows:  # running but hidden, minimized or off screen: put it on the main screen
        user32.ShowWindow(hwnd, 9)  # restore
        user32.SetWindowPos(hwnd, 0, 60, 60, 1280, 800, 0x0040)
        user32.SetForegroundWindow(hwnd)
    if windows:
        return
    exe = installed_obs()
    if not exe.exists():
        tray.notify("Couldn't find your OBS. Install it from obsproject.com.", "IRLDeck")
        return
    subprocess.Popen([str(exe), "--multi"], cwd=exe.parent)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
PREFS = DATA/"tray.json"

def with_windows(item=None):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, "IRLDeck")
        return True
    except OSError:
        return False

def toggle_with_windows(icon=None, item=None):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if with_windows():
            winreg.DeleteValue(key, "IRLDeck")
        else:  # opens quietly in the tray at sign-in
            pythonw = pathlib.Path(sys.executable).with_name("pythonw.exe")
            winreg.SetValueEx(key, "IRLDeck", 0, winreg.REG_SZ, f'"{pythonw}" "{APP/"tray.pyw"}"')

def auto_start(item=None):
    try:
        return json.loads(PREFS.read_text())["auto_start"]
    except (OSError, ValueError, KeyError):
        return False

def toggle_auto_start(icon=None, item=None):
    DATA.mkdir(exist_ok=True)
    PREFS.write_text(json.dumps({"auto_start": not auto_start()}))

def password_window():
    """Runs as its own process, so the window can't freeze the tray."""
    import tkinter as tk
    from tkinter import messagebox, simpledialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    new = simpledialog.askstring("IRLDeck", "New dashboard password (10+ characters).\n"
                                 "A running server restarts, which ends a live stream.", show="*", parent=root)
    if new is None:
        sys.exit(1)
    new = new.strip()
    if len(new) < 10:
        messagebox.showerror("IRLDeck", "That's too short. Nothing was changed.", parent=root)
        sys.exit(1)
    env = APP/".env"
    lines = [l for l in env.read_text(encoding="utf-8-sig").splitlines() if not l.startswith("DASH_PASSWORD=")]
    env.write_text("\n".join(["DASH_PASSWORD=" + new] + lines) + "\n", encoding="utf-8")
    messagebox.showinfo("IRLDeck", "Password changed. Sign in as me with the new one.", parent=root)

def change_password(icon=None, item=None):
    if subprocess.run([PY, str(APP/"tray.pyw"), "--password"], creationflags=NOWIN).returncode == 0 and running:
        stop()
        start()

if "--password" in sys.argv:
    password_window()
    sys.exit()

def ready(icon):
    icon.visible = True
    if auto_start():
        start()

def picture(color):
    img = Image.new("RGB", (64, 64), "#201d2c")
    ImageDraw.Draw(img).ellipse((14, 14, 50, 50), fill=color)
    return img

def refresh():
    tray.icon = picture("#2ecc71" if running else "#e5536b")
    tray.title = "IRLDeck: " + ("running" if running else "stopped")
    tray.update_menu()

def quit_app(icon, item):
    stop()
    icon.stop()

tray = pystray.Icon("irldeck", picture("#e5536b"), "IRLDeck: stopped", pystray.Menu(
    pystray.MenuItem("Start server", start, enabled=lambda i: not running),
    pystray.MenuItem("Stop server (ends the stream)", stop, enabled=lambda i: running),
    pystray.MenuItem("Open dashboard", lambda i, m: webbrowser.open("http://localhost:8787"), default=True),
    pystray.MenuItem("Open my OBS", open_my_obs),
    pystray.MenuItem("Change password", change_password),
    pystray.MenuItem("Start with Windows (in tray)", toggle_with_windows, checked=with_windows),
    pystray.MenuItem("Start server automatically", toggle_auto_start, checked=auto_start),
    pystray.MenuItem("Open logs folder", lambda i, m: (LOGS.mkdir(exist_ok=True), os.startfile(LOGS))),
    pystray.MenuItem("Quit", quit_app)))
threading.Thread(target=watch, daemon=True).start()
tray.run(setup=ready)
