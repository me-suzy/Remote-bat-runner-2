"""Starts the runner via signed mobile MQTT requests or the original ntfy link.

Outbound-only long poll, so no port forwarding. Runs at logon, hidden, through
the .vbs launcher in the Startup folder.
"""
import hmac
import threading
import json
import socket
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


launch_lock = threading.Lock()
last_start = None
console = None


def launch_server():
    global last_start, console
    if not launch_lock.acquire(False):
        return
    try:
        if (console is not None and console.poll() is None and
                last_start is not None and time.monotonic() - last_start < 45):
            log("Console still starting; duplicate ignored.")
            return
        # The runner has its own tunnel recovery. Never kill other Python apps.
        try:
            with socket.create_connection(("127.0.0.1", 5000), timeout=1):
                log("Server port already occupied. Skipping duplicate launch.")
                return
        except OSError:
            pass
        console = start_console()
        last_start = time.monotonic()
    finally:
        launch_lock.release()


def listen_mobile(secret):
    import paho.mqtt.client as mqtt
    key = secret.encode()
    channel = "runner/" + hmac.digest(key, b"channel", "sha256").hex()[:32]
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, transport="websockets")
    client.tls_set()

    def connected(client, userdata, flags, reason, properties):
        if not reason.is_failure:
            client.subscribe(channel, qos=1)

    seen = set()

    def received(client, userdata, msg):
        if msg.retain or msg.topic != channel or len(msg.payload) != 75:
            return
        stamp, _, signature = msg.payload.partition(b".")
        if not stamp.isdigit() or abs(time.time() - int(stamp)) > 20:
            return
        expected = hmac.digest(key, b"start:" + stamp, "sha256").hex().encode()
        if hmac.compare_digest(signature, expected):
            seen.difference_update([t for t in seen if t < time.time() - 20])
            if int(stamp) in seen:
                return
            seen.add(int(stamp))
            try:
                launch_server()
            except OSError as exc:
                log(f"Launch failed: {exc}")

    client.on_connect = connected
    client.on_message = received
    client.on_subscribe = lambda *args: log("Mobile subscription active.")
    client.connect_async("broker.hivemq.com", 8884, 45)
    client.loop_forever(retry_first_connection=True)


def start_console():
    log(f"Starting {START_BAT}")
    return subprocess.Popen(
        ["cmd.exe", "/d", "/c", "start.bat"],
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
    threading.Thread(target=listen_mobile, args=(secret,), daemon=True).start()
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
