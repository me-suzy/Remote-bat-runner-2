"""Starts the runner when a trigger arrives via ntfy.sh.

Outbound-only long poll, so no port forwarding. Runs at logon, hidden, through
the .vbs launcher in the Startup folder.
"""
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent
START_BAT = PROJECT_DIR / "start.bat"
URL_FILE = PROJECT_DIR / "current_url.txt"
CONFIG_FILE = BASE_DIR / "watcher_config.txt"
LOG_FILE = BASE_DIR / "watcher.log"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_config():
    """Topic on the first line, trigger secret on the second. Never committed."""
    try:
        # utf-8-sig: PowerShell's Set-Content -Encoding UTF8 prepends a BOM, which
        # would otherwise ride along inside the topic name and poison every request.
        lines = [l.strip() for l in CONFIG_FILE.read_text(encoding="utf-8-sig").splitlines()]
    except OSError:
        log(f"FATAL: {CONFIG_FILE} is missing.")
        sys.exit(1)
    values = [l for l in lines if l and not l.startswith("#")]
    if len(values) < 2:
        log(f"FATAL: {CONFIG_FILE} needs two lines: ntfy topic, then the secret.")
        sys.exit(1)
    return values[0], values[1]


def public_base():
    """The server's public address, as it last wrote it to current_url.txt."""
    try:
        first = URL_FILE.read_text(encoding="utf-8").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    base = first.split("/?k=")[0].strip()
    return base or None


def server_reachable() -> bool:
    """Whether the server answers over its public address.

    Checking only that port 5000 is open is what used to wedge this: a server
    whose tunnel had died still held the port, so every trigger was dismissed
    as 'already running' and nothing could be restarted from away.
    """
    base = public_base()
    if not base:
        return False
    probe = urllib.request.Request(
        base + "/health", headers={"ngrok-skip-browser-warning": "1"}
    )
    try:
        with urllib.request.urlopen(probe, timeout=15) as response:
            return response.status == 200 and b'"ok"' in response.read(200)
    except Exception:  # noqa: BLE001
        return False


def stop_stale() -> None:
    """Clear a half-dead server so the fresh one can take the port and domain."""
    try:
        subprocess.run(["taskkill", "/F", "/IM", "ngrok.exe"],
                       capture_output=True, timeout=20, creationflags=NO_WINDOW)
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
             "Where-Object { $_.CommandLine -like '*app.py*' } | "
             "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
            capture_output=True, timeout=40, creationflags=NO_WINDOW)
    except Exception:  # noqa: BLE001
        log("Could not fully clear the previous server; starting anyway.")


def launch_server() -> None:
    if server_reachable():
        log("Trigger received; the server already answers publicly. Nothing to do.")
        return
    log("Trigger valid. Clearing anything stale...")
    stop_stale()
    # A free ngrok account allows one session; the old one has to lapse first.
    time.sleep(20)
    log(f"Starting {START_BAT}")
    subprocess.Popen(
        ["cmd.exe", "/c", "start", "", str(START_BAT)],
        cwd=str(PROJECT_DIR),
        shell=False,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )


def main() -> None:
    topic, secret = load_config()
    if not START_BAT.exists():
        log(f"FATAL: {START_BAT} not found.")
        sys.exit(1)
    log(f"Watcher started. Topic {topic}, server {PROJECT_DIR}")
    since = str(int(time.time()))
    while True:
        try:
            url = f"https://ntfy.sh/{topic}/json?since={since}"
            with urllib.request.urlopen(url, timeout=320) as resp:
                log(f"Listening. Server reachable: {server_reachable()}")
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("event") != "message":
                        continue
                    if data.get("time"):
                        since = str(int(data["time"]) + 1)
                    if (data.get("message") or "").strip() == secret:
                        launch_server()
                    else:
                        log("Message with the wrong secret. Ignored.")
        except Exception as e:  # noqa: BLE001
            log(f"Connection dropped ({e!r}). Reconnecting in 5s...")
            time.sleep(5)


if __name__ == "__main__":
    main()
