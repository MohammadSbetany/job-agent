"""Command line: python3 -m jobagent <command>"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time

from . import ai, config, match, net, notify, profile, scan, service, sources, store, telegram

USAGE = """Job agent

  python3 -m jobagent setup       connect Telegram and the AI key, import companies, start in the background
  python3 -m jobagent run         run in this window (Ctrl+C stops it)
  python3 -m jobagent scan        one scan now, then exit (add --no-ai to only collect)
  python3 -m jobagent summary     send the daily summary now
  python3 -m jobagent status      show what is in the database
  python3 -m jobagent doctor      check the network, Telegram, the AI key and every source
  python3 -m jobagent score FILE  score a job description from a text file (prints, sends nothing)
  python3 -m jobagent probe       survey the companies that are not connected yet (writes state/probe/)
  python3 -m jobagent connect     try every way to connect the companies that are not read yet
  python3 -m jobagent keys        add more AI providers (used when Google's limit is reached) and test them
  python3 -m jobagent install     start in the background at login (add --keep-awake)
  python3 -m jobagent uninstall   stop the background service
"""


def _ask(prompt: str, default: str = "") -> str:
    try:
        v = input(prompt).strip()
    except EOFError:
        v = ""
    return v or default


def _yes(prompt: str, default: bool = True) -> bool:
    v = _ask(prompt + (" [Y/n] " if default else " [y/N] ")).lower()
    return default if not v else v.startswith("y")


# ---------------------------------------------------------------- setup

def setup_telegram() -> bool:
    env = config.load_env()
    print("\nSTEP 1 of 4: Telegram bot")
    if env.get("TELEGRAM_BOT_TOKEN") and store.kv_get("chat_id"):
        if not _yes("  A bot is already connected. Keep it?"):
            env.pop("TELEGRAM_BOT_TOKEN")
        else:
            return True
    if not env.get("TELEGRAM_BOT_TOKEN"):
        print("  1. In Telegram, open a chat with @BotFather and send /newbot\n"
              "  2. Choose a name and a username ending in 'bot'\n"
              "  3. BotFather replies with a token like 123456:ABC-DEF...\n")
        token = getpass.getpass("  Paste the token here (it stays hidden): ").strip()
        if not token:
            print("  No token entered.")
            return False
        config.write_env({"TELEGRAM_BOT_TOKEN": token})
    try:
        me = telegram.call("getMe")
    except Exception as e:                       # noqa: BLE001
        print("  Telegram did not accept the token: %s" % e)
        config.write_env({"TELEGRAM_BOT_TOKEN": ""})
        return False
    print("  Connected to @%s." % me.get("username"))
    print("  Now open https://t.me/%s and press START (or send any message). Waiting up to 3 minutes..." % me.get("username"))
    deadline = time.time() + 180
    offset = 0
    while time.time() < deadline:
        try:
            updates = telegram.get_updates(offset, timeout=20)
        except Exception:                        # noqa: BLE001
            time.sleep(3)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            chat = msg.get("chat") or {}
            if chat.get("type") != "private":
                continue
            who = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or "someone"
            handle = (" (@%s)" % chat["username"]) if chat.get("username") else ""
            if _yes("  Message received from %s%s. Is this you?" % (who, handle)):
                store.kv_set("chat_id", chat["id"])
                store.kv_set("tg_offset", offset)
                telegram.send("✅ Connected. I will send your job matches here.\nSetup continues on your computer.")
                return True
    print("  No message arrived. Run setup again when you are ready.")
    return False


def setup_ai() -> bool:
    env = config.load_env()
    print("\nSTEP 2 of 4: AI key (Google Gemini)")
    if env.get("GEMINI_API_KEY") and _yes("  A key is already saved. Keep it?"):
        pass
    else:
        print("  1. Open https://aistudio.google.com/apikey and sign in with a Google account\n"
              "  2. Press 'Create API key' and copy it\n"
              "  The free tier works. Google may use free-tier data to improve its products; turning on\n"
              "  billing avoids that and costs roughly $1-4 a month at this volume.\n"
              "  Your phone, email and address are never sent: only the profile built from your CV.\n")
        key = getpass.getpass("  Paste the key here (it stays hidden): ").strip()
        if not key:
            print("  No key entered.")
            return False
        config.write_env({"GEMINI_API_KEY": key})
    try:
        store.kv_set("ai_model", None)
        ai.resolve_model(force=True)
        out = ai.generate_json("Answer with a JSON object.", 'Reply with {"ok": true}')
        print("  AI works. Model: %s (answer: %s)" % (ai.resolve_model(), json.dumps(out)))
        return True
    except ai.AIError as e:
        print("  The AI check failed: %s" % e)
        return False


def setup() -> None:
    print("Job agent setup. Keys are stored only in %s on this computer." % config.ENV_FILE)
    service.init_state()
    if not setup_telegram():
        return
    if not setup_ai():
        return
    print("\nSTEP 3 of 4: companies")
    try:
        scan.import_company_list(force=True)
        c = notify.company_counts()
        print("  Imported the company list: %d I can read now, %d not connected yet (they are on the bot's /todo list)."
              % (c["reading"], c["unsupported"]))
        print("  Open directory: %d company job boards loaded." % (scan.load_directory() or
              store.db().execute("SELECT COUNT(*) AS n FROM dir_boards").fetchone()["n"]))
    except Exception as e:                       # noqa: BLE001
        print("  Could not import the company list now (%s). It will be retried at the first scan." % e)
    print("\nSTEP 4 of 4: run in the background")
    if sys.platform == "darwin":
        if _yes("  Start now and at every login?"):
            awake = _yes("  Keep the Mac awake while it is plugged in, so scans continue when you are away?", False)
            if service.install(keep_awake=awake):
                telegram.send("🚀 The job agent is running. The first scan has started: it reads every company, "
                              "so matches from jobs that are already open arrive over the next hour or two.\n\n/help "
                              "shows what you can do. /links lists every place to look for jobs.")
                print("\nDone. Watch Telegram. Logs: %s" % config.LOG_FILE)
                return
    print("\nSetup finished. Start it with: python3 -m jobagent run")


# ---------------------------------------------------------------- other commands

def doctor() -> None:
    ok = True

    def check(name, fn):
        nonlocal ok
        try:
            print("  ✓ %-34s %s" % (name, fn()))
        except Exception as e:                   # noqa: BLE001
            ok = False
            print("  ✗ %-34s %s" % (name, net.redact(str(e))[:140]))

    print("Python %s on %s" % (sys.version.split()[0], sys.platform))
    service.init_state()
    check("Telegram bot", lambda: "@" + telegram.call("getMe")["username"])
    check("Telegram chat registered", lambda: "yes" if telegram.chat_id() else (_ for _ in ()).throw(Exception("no: run setup")))
    check("AI key and model", lambda: ai.resolve_model(force=True))
    check("Greenhouse (JFrog)", lambda: "%d jobs" % len(sources.greenhouse("jfrog", content=False)))
    check("Lever (Mobileye)", lambda: "%d jobs" % len(sources.lever("mobileye", "eu")))
    check("Ashby (Wonderful)", lambda: "%d jobs" % len(sources.ashby("wonderful")))
    check("Comeet (Cyera)", lambda: "%d jobs" % len(sources.comeet("17.008", sources.comeet_token("cyera", "17.008"))))
    check("Himalayas", lambda: "%d jobs" % len(sources.himalayas(1)))
    check("Company list (shaharpolak.com)", lambda: "%d companies" % len(net.get_json(config.settings()["company_list_url"])["companies"]))
    print("\nAll good." if ok else "\nSome checks failed. Fix those first; the rest keeps working.")


def status() -> None:
    service.init_state()
    con = store.db()
    c = notify.company_counts()
    print("Companies: %d working, %d not read yet, %d not working, %d not connected" % (c["ok"], c["new"], c["failing"], c["unsupported"]))
    for r in con.execute("SELECT state, tier, COUNT(*) AS n FROM jobs GROUP BY state, tier ORDER BY state, tier"):
        print("  jobs %-8s %-10s %d" % (r["state"], r["tier"] or "-", r["n"]))
    print("AI calls today: %d · model: %s" % (ai.calls_today(), (store.kv_get("ai_model") or {}).get("name")))
    print("Last scan:", json.dumps(store.kv_get("last_scan"), ensure_ascii=False))


def score_file(path: str) -> None:
    service.init_state()
    text = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    a = ai.analyze_job(profile.to_prompt(profile.current()), {"description": text})
    d = match.decide(a, config.settings())
    print(json.dumps({"decision": d, "analysis": a}, ensure_ascii=False, indent=2))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="jobagent", add_help=False)
    p.add_argument("command", nargs="?", default="help")
    p.add_argument("arg", nargs="?")
    p.add_argument("--no-ai", action="store_true")
    p.add_argument("--keep-awake", action="store_true")
    p.add_argument("--test-only", action="store_true")
    a = p.parse_args(argv)
    cmd = a.command
    if cmd == "setup":
        setup()
    elif cmd == "run":
        service.run()
    elif cmd == "scan":
        service.setup_logging(console=True)
        service.init_state()
        print(json.dumps(scan.run_scan(use_ai=not a.no_ai), ensure_ascii=False, indent=2))
    elif cmd == "summary":
        service.init_state()
        notify.send_summary()
    elif cmd == "status":
        status()
    elif cmd == "doctor":
        doctor()
    elif cmd == "score":
        score_file(a.arg or "-")
    elif cmd == "probe":
        from . import probe
        service.init_state()
        probe.run()
    elif cmd == "connect":
        from . import connect
        service.init_state()
        connect.run(a.arg or "")
    elif cmd == "keys":
        from . import aitest
        service.init_state()
        aitest.run(ask=not a.test_only)
    elif cmd == "install":
        service.install(keep_awake=a.keep_awake)
    elif cmd == "uninstall":
        service.uninstall()
    else:
        print(USAGE)


if __name__ == "__main__":
    main()
