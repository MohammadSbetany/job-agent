"""The background service: answers Telegram at once, scans every 30 minutes, sends the daily summary."""
from __future__ import annotations

import logging
import logging.handlers
import os
import shutil
import sys
import threading
import time
from datetime import datetime

from . import ai, bot, config, notify, profile, scan, store, telegram

log = logging.getLogger("jobagent")
_scan_lock = threading.Lock()


def setup_logging(console: bool = False) -> None:
    config.ensure_dirs()
    root = logging.getLogger("jobagent")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(str(config.LOG_FILE), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler()
        sh.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(sh)


def init_state() -> None:
    """First-run housekeeping: database, profile, the CV file."""
    config.ensure_dirs()
    store.db()
    profile.current()
    seed_cv = config.PKG / "data" / "Mohammad_Sbetany_CV.pdf"
    if seed_cv.exists() and not any(p for p in config.CV_DIR.glob("*") if not p.name.startswith(".")):
        shutil.copy(str(seed_cv), str(config.CV_DIR / seed_cv.name))


def summary_due(now: datetime = None) -> bool:
    now = now or datetime.now()
    hh, mm = (int(x) for x in config.settings()["summary_time"].split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return False
    return store.kv_get("last_summary_date") != now.date().isoformat()


def do_scan() -> None:
    if not _scan_lock.acquire(blocking=False):
        return
    try:
        notify.resend_unsent_strong()
        scan.run_scan()
    except Exception:                            # noqa: BLE001
        log.exception("scan failed")
    finally:
        _scan_lock.release()


def auto_connect() -> None:
    """Now and then, try again the companies that are not connected yet (needs the AI to be available)."""
    if store.now() < (store.kv_get("autoconnect_next", 0) or 0) or store.kv_get("last_scan") is None:
        return
    if store.now() < (store.kv_get("ai_pause_until", 0) or 0) or ai.budget_left() < 40:
        return                                   # the AI is resting: come back when it is available
    if not _scan_lock.acquire(blocking=False):
        return
    try:
        store.kv_set("autoconnect_next", store.now() + 3600)    # if the round breaks, try again in an hour
        from . import connect
        connect.auto_round()
    except Exception:                            # noqa: BLE001
        log.exception("automatic connect round failed")
    finally:
        _scan_lock.release()


def scheduler(stop: threading.Event) -> None:
    """Runs in its own thread. Catches up by itself after the computer was asleep or off."""
    while not stop.is_set():
        try:
            cfg = config.settings()
            auto_connect()
            last = (store.kv_get("last_scan_started") or 0)
            if bot.scan_now.is_set() or time.time() - last >= cfg["scan_minutes"] * 60:
                bot.scan_now.clear()
                store.kv_set("last_scan_started", int(time.time()))
                do_scan()
            if telegram.chat_id() and summary_due():
                if store.kv_get("last_scan") is None:
                    pass                         # nothing has been read yet: wait for the first scan
                else:
                    try:
                        notify.send_summary()
                    except Exception:            # noqa: BLE001
                        log.exception("summary failed")
        except Exception:                        # noqa: BLE001
            log.exception("scheduler error")
        stop.wait(20)


def reader(stop: threading.Event) -> None:
    """Its own thread: keeps reading the waiting jobs with the AI, also while a scan is running."""
    stop.wait(15)
    while not stop.is_set():
        pause = 20
        try:
            if scan.pending_count():
                out = scan.score_pending(config.settings(), limit=40)
                pause = 60 if out.get("stopped") else 1
        except Exception:                        # noqa: BLE001
            log.exception("reading the waiting jobs failed")
            pause = 60
        stop.wait(pause)


def single_instance():
    """Refuse to run twice (two copies would send every alert twice)."""
    import fcntl
    config.ensure_dirs()
    f = open(str(config.STATE / "run.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("The job agent is already running (stop it with: python3 -m jobagent uninstall).")
        sys.exit(1)
    f.write(str(os.getpid()))
    f.flush()
    return f


def run() -> None:
    setup_logging(console=sys.stdout.isatty())
    env = config.load_env()
    if not env.get("TELEGRAM_BOT_TOKEN") or not env.get("GEMINI_API_KEY"):
        print("Not set up yet. Run: python3 -m jobagent setup")
        sys.exit(2)
    lock = single_instance()                     # noqa: F841 - held for the life of the process
    init_state()
    try:
        from . import connect
        connect.ensure_sites()
    except Exception:                            # noqa: BLE001
        log.exception("could not add the built-in job boards")
    log.info("job agent started (pid %d)", os.getpid())
    stop = threading.Event()
    threading.Thread(target=scheduler, args=(stop,), daemon=True, name="scheduler").start()
    threading.Thread(target=reader, args=(stop,), daemon=True, name="reader").start()
    offset = store.kv_get("tg_offset", 0) or 0
    backoff = 5
    try:
        while True:
            try:
                updates = telegram.get_updates(offset)
                backoff = 5
            except Exception as e:               # noqa: BLE001 - offline or Telegram hiccup
                log.warning("telegram polling: %s", e)
                time.sleep(backoff)
                backoff = min(120, backoff * 2)
                continue
            for upd in updates:
                offset = max(offset, upd["update_id"] + 1)
                store.kv_set("tg_offset", offset)
                bot.handle_update(upd)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        log.info("job agent stopped")


# ---------------------------------------------------------------- macOS background service

LABEL = "com.jobagent.agent"


def plist_path() -> str:
    return os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)


def plist_xml(keep_awake: bool) -> str:
    args = [sys.executable, "-m", "jobagent", "run"]
    if keep_awake and os.path.exists("/usr/bin/caffeinate"):
        args = ["/usr/bin/caffeinate", "-s"] + args      # no sleep while on mains power
    items = "".join("    <string>%s</string>\n" % a for a in args)
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>%s</string>
  <key>ProgramArguments</key>
  <array>
%s  </array>
  <key>WorkingDirectory</key><string>%s</string>
  <key>EnvironmentVariables</key>
  <dict><key>PYTHONUNBUFFERED</key><string>1</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>%s</string>
  <key>StandardErrorPath</key><string>%s</string>
</dict>
</plist>
""" % (LABEL, items, config.BASE, config.STATE / "service.log", config.STATE / "service.log")


def install(keep_awake: bool = False) -> bool:
    import subprocess
    if sys.platform != "darwin":
        print("Background install is for macOS. On this system run it yourself: python3 -m jobagent run")
        return False
    protected = [os.path.expanduser(p) for p in ("~/Documents", "~/Desktop", "~/Downloads")]
    if any(str(config.BASE).startswith(p) for p in protected):
        print("\nNote: this folder is inside Documents, Desktop or Downloads. macOS may block background\n"
              "programs there. If the service does not start, move the folder to your home folder\n"
              "(for example ~/job-agent) and run setup again.\n")
    config.ensure_dirs()
    path = plist_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(plist_xml(keep_awake))
    uid = os.getuid()
    target = "gui/%d/%s" % (uid, LABEL)

    def loaded() -> bool:
        return subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0

    try:
        before = config.LOG_FILE.stat().st_size
    except OSError:
        before = 0
    subprocess.run(["launchctl", "bootout", target], capture_output=True)
    for _ in range(60):                          # the old copy needs a moment to stop (longer in the middle of a scan)
        if not loaded():
            break
        time.sleep(0.5)
    r = None
    for _ in range(8):                           # "bootstrap" fails while the old copy is still going away: try again
        r = subprocess.run(["launchctl", "bootstrap", "gui/%d" % uid, path], capture_output=True, text=True)
        if r.returncode == 0 or loaded():
            break
        time.sleep(2)
    if not loaded():
        subprocess.run(["launchctl", "load", "-w", path], capture_output=True, text=True)
    if not loaded():
        print("Could not start the background service: %s" % ((r.stderr or r.stdout).strip() if r else "unknown error"))
        print("Try once more in a minute:  python3 -m jobagent install")
        return False
    subprocess.run(["launchctl", "kickstart", target], capture_output=True)
    for _ in range(40):                          # believe it only when the new copy has written its first line
        try:
            with open(str(config.LOG_FILE), "rb") as f:
                f.seek(before)
                if b"job agent started" in f.read():
                    print("Background service installed and running. It starts by itself when you log in.")
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    print("The background service is installed, but it has not reported that it started.")
    try:
        tail = (config.STATE / "service.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:]
        if tail:
            print("Its last messages:\n  " + "\n  ".join(tail))
    except OSError:
        pass
    print("Check in a minute with:  python3 -m jobagent status")
    return False


def uninstall() -> None:
    import subprocess
    if sys.platform != "darwin":
        return
    subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL)], capture_output=True)
    try:
        os.remove(plist_path())
    except OSError:
        pass
    print("Background service removed. Your data in the state folder is untouched.")
