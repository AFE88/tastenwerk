"""Hintergrunddienst steuern: Status, Start, Stopp, Pause, Autostart, Claude-Status."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
LAUNCHER = PROJECT / "bin" / "tastenwerk"


def _private_dir(path: Path) -> Path:
    """Ordner nur für diesen Benutzer anlegen; einen fremden oder offenen nicht verwenden."""
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError(f"{path} gehört nicht dir allein – Tastenwerk benutzt den Ordner nicht. "
                           "Bitte entfernen oder XDG_RUNTIME_DIR setzen.")
    return path


def _runtime_dir() -> Path:
    env = os.environ.get("XDG_RUNTIME_DIR")
    if env:
        return Path(env)
    run = Path(f"/run/user/{os.getuid()}")
    if run.is_dir() and run.stat().st_uid == os.getuid():
        return run
    return _private_dir(Path(f"/tmp/tastenwerk-{os.getuid()}"))


RUNTIME = _runtime_dir()
LOCK = RUNTIME / "tastenwerk.lock"
SOCKET = RUNTIME / "tastenwerk.sock"
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
AUTOSTART = XDG_CONFIG / "autostart" / "tastenwerk.desktop"
LOG_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "tastenwerk"
PAUSED_FILE = LOG_DIR / "paused"   # vorhanden = über das Tray pausiert
LOG_FILE = LOG_DIR / "tastenwerk.log"
APP_ID = "de.tastenwerk.Tastenwerk"
CLIP_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "tastenwerk" / "clipboard"
DESKTOP_FILE = Path.home() / ".local" / "share" / "applications" / f"{APP_ID}.desktop"
ICON_SRC = PROJECT / "data" / "tastenwerk.svg"
ICON_DST = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"


def running_pid() -> int | None:
    try:
        pid = int(LOCK.read_text().strip())
        os.kill(pid, 0)
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        return None
    # PID könnte wiederverwendet sein – prüfen, ob es wirklich Tastenwerk ist
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
    except OSError:
        return None
    return pid if "tastenwerk" in cmd and " run" in cmd else None


def start() -> bool:
    if running_pid():
        return True
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_FILE, "a", encoding="utf-8")
    subprocess.Popen([str(LAUNCHER), "run"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     start_new_session=True)
    for _ in range(40):
        time.sleep(0.05)
        if running_pid():
            return True
    return False


def stop() -> bool:
    pid = running_pid()
    if not pid:
        return True
    os.kill(pid, signal.SIGTERM)
    for _ in range(40):
        time.sleep(0.05)
        if not running_pid():
            return True
    return False


def _signal(sig) -> bool:
    pid = running_pid()
    if pid:
        os.kill(pid, sig)
        return True
    return False


def send_command(text: str) -> bool:
    """Einen Befehl an den laufenden Dienst schicken (z. B. „clipboard show“)."""
    import socket
    if not running_pid():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(str(SOCKET))
            s.sendall(text.encode() + b"\n")
        return True
    except OSError:
        return False


def reload() -> bool:
    return _signal(signal.SIGHUP)


def pause() -> bool:
    return _signal(signal.SIGUSR1)


def resume() -> bool:
    return _signal(signal.SIGUSR2)


def autostart_enabled() -> bool:
    return AUTOSTART.exists()


def set_autostart(on: bool):
    if not on:
        if AUTOSTART.exists():
            AUTOSTART.unlink()
        return
    AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART.write_text(
        "[Desktop Entry]\nType=Application\nName=Tastenwerk (Hintergrund)\n"
        "Comment=Tastenkürzel, Tastenfolgen und Fenster-Aktionen\n"
        f"Exec={LAUNCHER} run\nIcon={APP_ID}\nNoDisplay=true\n"
        "X-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=3\nTerminal=false\n", encoding="utf-8")


def install_launcher() -> bool:
    """Eintrag im Programm-Menü anlegen (einmalig). True, wenn neu angelegt."""
    new = not DESKTOP_FILE.exists()
    DESKTOP_FILE.parent.mkdir(parents=True, exist_ok=True)
    if ICON_SRC.exists():
        ICON_DST.parent.mkdir(parents=True, exist_ok=True)
        ICON_DST.write_bytes(ICON_SRC.read_bytes())
    DESKTOP_FILE.write_text(
        "[Desktop Entry]\nType=Application\nName=Tastenwerk\n"
        "GenericName=Tastenkürzel & Makros\n"
        "Comment=Tastenkürzel, Tastenfolgen, Text-Bausteine und Fenster-Aktionen\n"
        f"Exec={LAUNCHER} gui\nIcon={APP_ID}\nTerminal=false\n"
        "Categories=Utility;GTK;\nKeywords=Shortcut;Kürzel;Hotkey;Makro;BetterTouchTool;Text;\n"
        f"StartupWMClass={APP_ID}\nStartupNotify=true\n", encoding="utf-8")
    subprocess.run(["update-desktop-database", str(DESKTOP_FILE.parent)], capture_output=True)
    subprocess.run(["gtk-update-icon-cache", "-q", "-t", str(ICON_DST.parents[3])], capture_output=True)
    return new


def claude_status(command: str = "claude") -> dict:
    """{"found": bool, "path": str|None, "logged_in": bool, "method": str}"""
    from .ai import find_claude
    exe = find_claude(command)
    if not exe:
        return {"found": False, "path": None, "logged_in": False, "method": ""}
    try:
        r = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, timeout=15)
        data = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, ValueError, OSError):
        data = {}
    return {"found": True, "path": exe, "logged_in": bool(data.get("loggedIn")),
            "method": data.get("authMethod", ""), "email": data.get("email") or data.get("account", "")}


def _in_ram(path: Path) -> bool:
    """Liegt der Ordner auf einem Dateisystem im Arbeitsspeicher?"""
    path, best, kind = path.resolve(), "", ""
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            _dev, mount, fs = line.split()[:3]
            mount = mount.replace("\\040", " ")
            if path.is_relative_to(mount) and len(mount) >= len(best):
                best, kind = mount, fs
    except (OSError, ValueError):
        return False
    return kind in ("tmpfs", "ramfs")


def clip_memory_dir() -> Path | None:
    """Ordner für den Verlauf im Arbeitsspeicher (verschwindet beim Abmelden bzw. Neustart)."""
    if _in_ram(RUNTIME):
        return RUNTIME / "tastenwerk-clipboard"
    shm = Path("/dev/shm")
    if shm.is_dir() and _in_ram(shm):
        try:
            return _private_dir(shm / f"tastenwerk-{os.getuid()}") / "clipboard"
        except (OSError, RuntimeError):
            pass
    return None


def clip_dir(storage: str) -> Path | None:
    return clip_memory_dir() if storage == "memory" else CLIP_DIR


def write_history(folder: Path, items: list[dict]):
    """Verlauf in einen nur für den Nutzer lesbaren Ordner schreiben."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    tmp = folder / "history.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "items": items}, f, ensure_ascii=False)
    os.replace(tmp, folder / "history.json")


def read_history(folder: Path) -> list[dict]:
    data = json.loads((folder / "history.json").read_text(encoding="utf-8"))
    return [i for i in data.get("items", []) if isinstance(i, dict) and i.get("kind")]


def _histories():
    """Vorhandene Verläufe – kurz nach dem Umstellen des Speicherorts kann es noch der alte sein."""
    for folder in (CLIP_DIR, clip_memory_dir()):
        if folder is None:
            continue
        try:
            yield folder, read_history(folder)
        except (OSError, ValueError, AttributeError):
            continue


def clipboard_stats() -> tuple[int, int]:
    """(Einträge, davon angeheftet) im Zwischenablage-Verlauf."""
    items = [i for _, lst in _histories() for i in lst]
    return len(items), sum(1 for i in items if i.get("pinned"))


def clipboard_clear(keep_pinned: bool = True) -> int:
    """Verlauf leeren (ohne GTK 3 – auch aus der Oberfläche nutzbar). Gibt die Zahl gelöschter Einträge zurück."""
    removed = 0
    for folder, items in list(_histories()):
        keep = [i for i in items if keep_pinned and i.get("pinned")]
        files = {i.get("file") for i in keep if i.get("file")}
        write_history(folder, keep)
        for i in items:
            if i not in keep and i.get("file") and i["file"] not in files:
                try:
                    (folder / "images" / i["file"]).unlink()
                except OSError:
                    pass
        removed += len(items) - len(keep)
    if removed:
        reload()   # laufender Dienst liest den Verlauf neu
    return removed
