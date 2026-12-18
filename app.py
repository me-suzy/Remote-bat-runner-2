"""Remote .bat runner + recent-files browser, exposed via ngrok."""
import os
import hashlib
import glob
import logging
import re
import secrets
import subprocess
import sys
import threading
import urllib.request
from datetime import datetime, time
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, session, redirect
from pyngrok import conf, ngrok

import config

BASE_DIR = Path(__file__).resolve().parent
BAT_PATH = Path(config.BAT_PATH)
SCAN_ROOT = Path(config.SCAN_ROOT) if getattr(config, "SCAN_ROOT", None) else None
SECRET_FILE = BASE_DIR / "secret.txt"
TOKEN_FILE = BASE_DIR / "ngrok_token.txt"
URL_FILE = BASE_DIR / "current_url.txt"
CHATGPT_SCRIPT = BASE_DIR / "scripts" / "open_chatgpt.ps1"
CLAUDE_SCRIPT = BASE_DIR / "scripts" / "open_claude.ps1"


def load_or_create_secret() -> str:
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    value = secrets.token_urlsafe(24)
    SECRET_FILE.write_text(value, encoding="utf-8")
    return value


def load_ngrok_token() -> str:
    token = os.environ.get("NGROK_AUTHTOKEN")
    if token:
        return token.strip()
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    sys.exit(
        "Missing ngrok authtoken. Create ngrok_token.txt in this folder "
        "or set the NGROK_AUTHTOKEN environment variable. "
        "Get a free token at https://dashboard.ngrok.com/get-started/your-authtoken"
    )


SECRET = load_or_create_secret()
app = Flask(__name__, static_folder="static", template_folder="templates")
from remote_web import remote
app.register_blueprint(remote)
app.config['MAX_CONTENT_LENGTH'] = 32768

app.secret_key = SECRET
# Lax, not Strict: the phone page lives on github.io, and a Strict cookie is
# withheld on a navigation that starts from another site - so the redirect
# that follows key validation arrived without a session and was refused.
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=True)
# Query credentials must never reach the development access log.
logging.getLogger("werkzeug").disabled = True

@app.before_request
def authenticate():
    if request.path.startswith("/static/") or request.path in ("/manifest.webmanifest", "/health"):
        return None
    key = request.args.get("k") or request.headers.get("X-Key")
    if key is not None:
        if not secrets.compare_digest(key, SECRET):
            abort(403)
        session["authorized"] = True
        if request.method == "GET" and "k" in request.args:
            return redirect(request.path)
    if not session.get("authorized"):
        abort(403)
    if request.method == "POST" and not key and request.headers.get("X-Requested-With") != "RemoteRunner":
        abort(403)

@app.after_request
def privacy_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers['X-Frame-Options'] = 'DENY'
    return response


# -- Routes ----------------------------------------------------------------

@app.route("/")
def index():
    return render_template(
        "index.html",
        title=config.APP_TITLE,
        files_enabled=SCAN_ROOT is not None,
        chatgpt_enabled=CHATGPT_SCRIPT.exists(),
        claude_enabled=CLAUDE_SCRIPT.exists(),
    )


@app.route("/run", methods=["POST"])
def run_bat():
    if not BAT_PATH.exists():
        return jsonify(ok=False, error=f"Missing file: {BAT_PATH}"), 500
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", "start", "", str(BAT_PATH)],
            cwd=str(BAT_PATH.parent),
            shell=False,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        return jsonify(ok=True, message="Started")
    except Exception as e:  # noqa: BLE001
        return jsonify(ok=False, error=str(e)), 500


@app.route("/files")
def files_page():
    if SCAN_ROOT is None:
        return "SCAN_ROOT is not configured in config.py", 500
    return render_template(
        "files.html",
        root=str(SCAN_ROOT),
        pdfs=_latest_pdfs(SCAN_ROOT, config.SCAN_FILE_LIMIT, config.SCAN_FILE_EXTS),
        folders=_latest_folders(SCAN_ROOT, config.SCAN_FOLDER_LIMIT),
        scanned_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        exts=", ".join(config.SCAN_FILE_EXTS),
        daily_pdf_count=_daily_pdf_count(),
        daily_window=_daily_pdf_window_label(),
    )


@app.route("/chatgpt")
def chatgpt_page():
    return render_template("chatgpt.html")


def _launch_desktop_app(script, label):
    """Run one of the scripts/open_*.ps1 launchers in the logged-in desktop session."""
    if not script.exists():
        return jsonify(ok=False, error=f"Missing file: {script}"), 500
    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            error = (completed.stderr or completed.stdout or "PowerShell failed").strip()
            return jsonify(ok=False, error=error), 500
        message = (completed.stdout or f"{label} started on laptop").strip()
        return jsonify(ok=True, message=message)
    except subprocess.TimeoutExpired:
        # Looking the app up through Get-StartApps / Get-AppxPackage is slow on a
        # busy machine, so a timeout here usually means slow, not failed.
        return jsonify(
            ok=True,
            message=f"{label} is taking a while to start - check the laptop in a few seconds.",
        )
    except Exception as e:  # noqa: BLE001
        return jsonify(ok=False, error=str(e)), 500


@app.route("/open-chatgpt", methods=["POST"])
def open_chatgpt():
    return _launch_desktop_app(CHATGPT_SCRIPT, "ChatGPT")


@app.route("/claude")
def claude_page():
    return render_template("claude.html")


@app.route("/open-claude", methods=["POST"])
def open_claude():
    return _launch_desktop_app(CLAUDE_SCRIPT, "Claude")


@app.errorhandler(403)
def forbidden(_e):
    """Explain the usual cause instead of the bare werkzeug page.

    ngrok's free-tier interstitial drops the query string when a visitor clicks
    through it, so the request that lands here often has no key at all.
    """
    return (
        "<!doctype html><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Key needed</title>"
        "<style>body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;"
        "background:#0f172a;color:#f8fafc;display:flex;min-height:100vh;margin:0;"
        "align-items:center;justify-content:center;padding:24px;text-align:center}"
        "div{max-width:30rem}p{opacity:.8;line-height:1.5}</style>"
        "<div><h1>Key needed</h1>"
        "<p>This page opened without its access key, so the server refused it.</p>"
        "<p>Open it again from your saved private link. If ngrok showed you a "
        "warning page just before this, that is what dropped the key \u2014 tap "
        "your link once more and it will go through.</p></div>",
        403,
    )


@app.route("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.webmanifest")


@app.route("/health", methods=["GET", "POST", "OPTIONS"])
def health():
    """Unauthenticated liveness probe the phone page can read cross-origin.

    ngrok's own offline page carries no CORS header, so a browser fetch of this
    route fails whenever the laptop is not actually serving. Returns no data
    about the machine beyond the fact that the server is up.

    POST matters: on ngrok's free tier a GET from a browser is answered with an
    HTML interstitial instead of this route, and that page fails the check just
    like a dead server would.
    """
    response = jsonify(ok=True, tunnel=dict(_tunnel_stats))
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "ngrok-skip-browser-warning"
    response.headers["Access-Control-Max-Age"] = "86400"
    response.headers["Cache-Control"] = "no-store"
    return response


# -- Helpers ---------------------------------------------------------------

def _human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def _fmt_date(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _latest_pdfs(root: Path, limit: int, exts):
    """Top-level files in root with one of the given extensions, newest first."""
    exts_lower = tuple(e.lower() for e in exts)
    items = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if not entry.name.lower().endswith(exts_lower):
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                items.append((st.st_mtime, st.st_size, Path(entry.path)))
    except OSError:
        pass
    items.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "name": p.name,
            "path": str(p),
            "size": _human_size(int(size)),
            "date": _fmt_date(mtime),
        }
        for mtime, size, p in items[:limit]
    ]


def _daily_pdf_window():
    """Return today's local [start, end) timestamps for the download-count window."""
    start_hour = int(getattr(config, "DAILY_PDF_COUNT_START_HOUR", 5))
    end_hour = int(getattr(config, "DAILY_PDF_COUNT_END_HOUR", 8))
    now = datetime.now()
    start = datetime.combine(now.date(), time(hour=start_hour))
    end = datetime.combine(now.date(), time(hour=end_hour))
    return start.timestamp(), end.timestamp(), start_hour, end_hour


def _daily_pdf_window_label() -> str:
    _, _, start_hour, end_hour = _daily_pdf_window()
    return f"{start_hour:02d}:00–{end_hour:02d}:00"


def _auto_daily_scan_roots(root: Path):
    """
    Roots to inspect for PDFs that were downloaded earlier in the day.

    The root itself is scanned only at top level. Subfolders whose names look
    like temporary/merge areas are scanned recursively because the download
    workflow may move the original PDFs there after download.
    """
    roots = []
    if root is None:
        return roots

    # Always include only the top level of SCAN_ROOT, where files first arrive.
    if root.exists():
        roots.append((root, False))

    explicit = getattr(config, "DAILY_PDF_COUNT_ROOTS", None)
    if explicit:
        for item in explicit:
            p = Path(item)
            if p.exists() and p != root:
                roots.append((p, True))
        return roots

    hints = tuple(
        str(x).lower()
        for x in getattr(
            config,
            "DAILY_PDF_COUNT_FOLDER_HINTS",
            ("temp", "tempor", "merge"),
        )
    )
    try:
        with os.scandir(root) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                name = entry.name.lower()
                if any(h in name for h in hints):
                    roots.append((Path(entry.path), True))
    except OSError:
        pass
    return roots


def _iter_pdf_files(root: Path, recursive: bool, exts_lower):
    """Yield Path objects for matching files, tolerating transient move/delete errors."""
    if recursive:
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                # Skip Windows/system folders and our state folders if encountered.
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith("$")
                    and d.lower() not in {"system volume information", "state_change_logs", "state_backups"}
                ]
                for name in filenames:
                    if name.lower().endswith(exts_lower):
                        yield Path(dirpath) / name
        except OSError:
            return
    else:
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(exts_lower):
                        yield Path(entry.path)
        except OSError:
            return


def _confirmed_download_names(start_ts, end_ts):
    """Recover source names from completed batch sessions wholly inside the window.

    The existing downloader writes 'Confirmat pe disk' only after completion.
    Batch headers/footers carry local timestamps; sessions crossing a boundary
    cannot be assigned exact download times and are deliberately ignored.
    """
    names = set()
    stamp_re = re.compile(r"Data:\s+\w+\s+(\d{2}/\d{2}/\d{4})\s+(\d{1,2}:\d{2}:\d{2})")
    confirmed_re = re.compile(r"Confirmat pe disk:\s*(.+\.pdf)\s+\([1-9]\d* bytes\)", re.I)
    for pattern in getattr(config, "DAILY_PDF_LOG_GLOBS", ()):
        for filename in glob.glob(pattern):
            try:
                if Path(filename).stat().st_mtime < start_ts:
                    continue
                pending, session_start = set(), None
                with open(filename, encoding="utf-8", errors="replace") as stream:
                    for line in stream:
                        stamp = stamp_re.search(line)
                        if stamp:
                            ts = datetime.strptime(" ".join(stamp.groups()), "%m/%d/%Y %H:%M:%S").timestamp()
                            if session_start is not None and start_ts <= session_start <= ts < end_ts:
                                names.update(pending)
                            pending, session_start = set(), ts
                        match = confirmed_re.search(line)
                        if match:
                            pending.add(match.group(1).strip().lower())
            except (OSError, ValueError):
                continue
    return names


_HASH_CACHE = {}
_HASH_CACHE_MAX = 20000


def _file_digest(p: Path, st):
    """SHA-256 of a file, cached while its size and mtime stay unchanged."""
    key = (str(p), st.st_size, int(st.st_mtime))
    cached = _HASH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        digest = hashlib.sha256()
        with p.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    value = digest.digest()
    if len(_HASH_CACHE) >= _HASH_CACHE_MAX:
        _HASH_CACHE.clear()
    _HASH_CACHE[key] = value
    return value


def _compute_daily_pdf_count() -> int:
    """Count unique PDFs modified today during the configured morning window."""
    if SCAN_ROOT is None:
        return 0
    start_ts, end_ts, _, _ = _daily_pdf_window()
    exts_lower = tuple(e.lower() for e in getattr(config, "SCAN_FILE_EXTS", (".pdf",)))
    seen = set()
    disk_names = set()
    pattern = getattr(config, "DAILY_PDF_NAME_PATTERN", None)

    for root, recursive in _auto_daily_scan_roots(SCAN_ROOT):
        for p in _iter_pdf_files(root, recursive, exts_lower):
            if pattern and not re.search(pattern, p.name, re.IGNORECASE):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if not (start_ts <= st.st_mtime < end_ts):
                continue
            # A file can temporarily exist in more than one workflow folder.
            # Match source name and content, even when copied timestamps differ.
            digest = _file_digest(p, st)
            if digest is None:
                continue
            seen.add((p.name.lower(), digest))
            disk_names.add(p.name.lower())
    recovered = _confirmed_download_names(start_ts, end_ts)
    return len(seen) + len(recovered - disk_names)


_DAILY_COUNT_TTL = 300
_DAILY_COUNT_LOCK = threading.Lock()
_DAILY_COUNT_STATE = {"value": None, "computed_at": 0.0, "running": False}


def _refresh_daily_pdf_count():
    try:
        value = _compute_daily_pdf_count()
    except Exception:  # noqa: BLE001
        logging.exception("daily PDF count failed")
        value = None
    with _DAILY_COUNT_LOCK:
        if value is not None:
            _DAILY_COUNT_STATE["value"] = value
            _DAILY_COUNT_STATE["computed_at"] = datetime.now().timestamp()
        _DAILY_COUNT_STATE["running"] = False


def _daily_pdf_count():
    """Last known count, returned immediately; the scan itself runs in the background.

    Walking the download folders and hashing their PDFs can take minutes once the
    day's files pile up, which is longer than ngrok will hold a request open.
    """
    now = datetime.now().timestamp()
    with _DAILY_COUNT_LOCK:
        value = _DAILY_COUNT_STATE["value"]
        stale = now - _DAILY_COUNT_STATE["computed_at"] > _DAILY_COUNT_TTL
        if stale and not _DAILY_COUNT_STATE["running"]:
            _DAILY_COUNT_STATE["running"] = True
            threading.Thread(target=_refresh_daily_pdf_count, daemon=True).start()
    return "…" if value is None else value


def _latest_folders(root: Path, limit: int):
    """Top-level folders in root, newest first."""
    items = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if entry.name.startswith("$") or entry.name.lower() == "system volume information":
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                items.append((st.st_mtime, Path(entry.path)))
    except OSError:
        pass
    items.sort(key=lambda x: x[0], reverse=True)
    return [
        {"name": p.name, "path": str(p), "date": _fmt_date(mtime)}
        for mtime, p in items[:limit]
    ]


# -- Tunnel ----------------------------------------------------------------

_public_url = None


def start_tunnel() -> str:
    global _public_url
    conf.get_default().auth_token = load_ngrok_token()
    kwargs = {"proto": "http", "inspect": False}
    if config.NGROK_DOMAIN:
        kwargs["domain"] = config.NGROK_DOMAIN
    tunnel = ngrok.connect(config.PORT, **kwargs)
    url = tunnel.public_url.replace("http://", "https://")
    _public_url = url
    _tunnel_stats["opened_at"] = _stamp()
    home = f"{url}/?k={SECRET}"
    files = f"{url}/files?k={SECRET}"
    chatgpt = f"{url}/chatgpt?k={SECRET}"
    remote_url = f"{url}/remote?k={SECRET}"
    URL_FILE.write_text(home + "\n" + files + "\n" + chatgpt + "\n" + remote_url + "\n", encoding="utf-8")
    print("Private mobile links saved in current_url.txt", flush=True)
    return home



TUNNEL_CHECK_SECONDS = 120
TUNNEL_FAILURES_BEFORE_REBUILD = 2
_tunnel_tick = threading.Event()

# Reported by /health so the tunnel's behaviour can be read from outside; a
# server started by the scheduled task has nowhere to print.
_tunnel_stats = {
    "opened_at": None,
    "checks_failed": 0,
    "rebuilds": 0,
    "last_rebuild_at": None,
    "last_result": None,
}


def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _tunnel_serves_app() -> bool:
    """True when the public URL still reaches this process.

    Asking ngrok whether it has a tunnel is not enough: the agent can hold the
    domain while nothing behind it answers. Fetching our own /health over the
    public address tests the whole path at once.
    """
    if not _public_url:
        return False
    probe = urllib.request.Request(
        _public_url + "/health",
        headers={"ngrok-skip-browser-warning": "1"},
    )
    try:
        with urllib.request.urlopen(probe, timeout=20) as response:
            return response.status == 200 and b'"ok"' in response.read(200)
    except Exception:  # noqa: BLE001
        return False


def _kill_stray_agents() -> None:
    """Stop agents pyngrok did not start.

    ngrok.kill() only stops the one this process launched. An orphan left by an
    earlier run keeps the reserved domain, and the next connect is refused with
    ERR_NGROK_334 for as long as it lives.
    """
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", "ngrok.exe"],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # noqa: BLE001
        logging.exception("could not stop stray ngrok agents")


def _rebuild_tunnel() -> bool:
    try:
        ngrok.kill()
    except Exception:  # noqa: BLE001
        logging.exception("could not stop the ngrok agent")
    _kill_stray_agents()
    # A free account allows one session, and the reserved domain stays claimed
    # until the old one lapses - connecting sooner is refused outright.
    _tunnel_tick.wait(60)
    try:
        start_tunnel()
        logging.warning("tunnel rebuilt: %s", _public_url)
        return True
    except Exception:  # noqa: BLE001
        logging.exception("could not rebuild the tunnel")
        return False


def _watch_tunnel() -> None:
    """Rebuild the tunnel whenever the public address stops reaching us.

    pyngrok opens it once at startup and never reopens it, so a dropped session
    leaves a healthy server behind a dead address - the one failure that cannot
    be repaired from away, because the phone can no longer talk to the laptop.
    """
    failures = 0
    while not _tunnel_tick.wait(TUNNEL_CHECK_SECONDS):
        if _tunnel_serves_app():
            failures = 0
            _tunnel_stats["checks_failed"] = 0
            _tunnel_stats["last_result"] = "ok " + _stamp()
            continue
        failures += 1
        _tunnel_stats["checks_failed"] = failures
        _tunnel_stats["last_result"] = "unreachable " + _stamp()
        logging.warning("tunnel unreachable (%d in a row)", failures)
        if failures >= TUNNEL_FAILURES_BEFORE_REBUILD:
            _tunnel_stats["rebuilds"] += 1
            _tunnel_stats["last_rebuild_at"] = _stamp()
            if _rebuild_tunnel():
                failures = 0
                _tunnel_stats["checks_failed"] = 0


if __name__ == "__main__":
    start_tunnel()
    threading.Thread(target=_watch_tunnel, daemon=True).start()
    app.run(host="127.0.0.1", port=config.PORT, debug=False, use_reloader=False)
