"""Handles what you send to the bot: commands, pasted jobs, profile changes, CV files."""
from __future__ import annotations

import io
import json
import logging
import re
import threading
import uuid
import zipfile
from datetime import datetime

from . import ai, config, match, net, notify, profile, scan, sources, store, telegram
from .text import clip, esc, html_to_text

log = logging.getLogger("jobagent")
scan_now = threading.Event()        # set by /scan, read by the scheduler

HELP = """<b>Job agent</b> — I read company career pages every 30 minutes and match jobs to your \
profile by their requirements.

<b>You get</b>
• 🔔 a message at once for every strong match
• 📋 a summary every day at {summary} (worth a try, unclear, rejected with reasons)

<b>Things you can do</b>
• <b>Paste a job description</b> → I score it with the same rules
• <b>Write a change</b>, e.g. <i>add Docker, I used it in my project</i> / <i>remove PHP</i> → updates your profile
• <b>Send a CV file</b> (PDF or Word) → I show what changed before saving

<b>Commands</b>
/links — every place to look for jobs, in one list
/not_included — sites and companies I do not read, with links
/companies — companies I watch (add a word to search, or <code>all</code>)
/add <i>link</i> [name] — watch a company's careers page
/remove <i>name</i> — stop watching a company
/profile — what I know about you · /undo · /cv
/summary — send the summary now · /scan — check now
/status — is everything working · /todo — sources still to add"""

URL_RE = re.compile(r"https?://\S+")


# ---------------------------------------------------------------- helpers

def _reply(text: str, buttons=None):
    return telegram.send(text, buttons)


def _confirm(kind: str, payload, question: str, yes: str = "Yes", no: str = "No") -> None:
    pid = store.add_pending(kind, payload)
    _reply(question, [[(yes, "ok:%d" % pid), (no, "no:%d" % pid)]])


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    return html_to_text(re.sub(r"<w:tab/>", " ", xml))


# ---------------------------------------------------------------- commands

def cmd_companies(arg: str) -> None:
    arg = arg.strip()
    c = notify.company_counts()
    if arg.lower() == "all":
        lines = ["Companies watched by the job agent, %s" % datetime.now().strftime("%Y-%m-%d"), ""]
        for status, title in (("ok", "WORKING"), ("new", "NOT READ YET"), ("failing", "NOT WORKING"),
                              ("unsupported", "NOT CONNECTED YET (site cannot be read automatically)")):
            rows = store.companies("status=?", (status,))
            if rows:
                lines.append("== %s (%d) ==" % (title, len(rows)))
                lines += ["%s | %s | %s" % (r["name"], ("%d open jobs" % r["jobs_open"]) if status == "ok" else
                                            (r["last_error"] or ""), r["url"] or "") for r in rows]
                lines.append("")
        telegram.send_document("companies.txt", "\n".join(lines).encode("utf-8"), "All companies")
        return
    if arg:
        rows = store.companies("status!='removed' AND name LIKE ?", ("%" + arg + "%",))
        if not rows:
            _reply("No company matches “%s”." % esc(arg))
            return
        label = {"ok": "✅ working", "new": "🕓 not read yet", "failing": "⚠️ not working",
                 "unsupported": "🧩 not connected yet"}
        _reply("\n".join('• <a href="%s">%s</a> — %s%s' % (
            esc(r["url"] or ""), esc(r["name"]), label.get(r["status"], r["status"]),
            ", %d open jobs" % r["jobs_open"] if r["status"] == "ok" else
            (" (%s)" % esc(clip(r["last_error"] or "", 80)) if r["status"] == "failing" else "")) for r in rows[:40]))
        return
    failing = store.companies("status='failing'")
    out = ["🏢 <b>Companies</b>",
           "✅ %d working · 🕓 %d not read yet · ⚠️ %d not working · 🧩 %d not connected yet" % (
               c["ok"], c["new"], c["failing"], c["unsupported"])]
    if failing:
        out.append("\n<b>Not working:</b> " + esc(", ".join(r["name"] for r in failing[:30])))
    out.append("\n/companies <i>word</i> to search · /companies all for the full list as a file")
    out.append("/add <i>link</i> to watch another company · /todo for the ones not connected yet")
    out.append('\nList source: <a href="https://www.shaharpolak.com/who-is-hiring">shaharpolak.com</a>')
    _reply("\n".join(out))


def cmd_add(arg: str) -> None:
    m = URL_RE.search(arg or "")
    if not m:
        _reply("Send it like this:\n<code>/add https://jobs.lever.co/company Company name</code>")
        return
    url = m.group(0).rstrip(".,)")
    name = (arg.replace(m.group(0), "").strip() or "").strip()
    det = sources.detect(url)
    found_via = ""
    if not det:
        hidden = scan.discover_ats(url)          # their own site often embeds a job system we can read
        if hidden:
            found_via = url
            url = hidden
            det = sources.detect(url)
    if not name:
        name = (det["extra"].get("slug") or det["board"]) if det else (re.sub(r"^www\.", "", url.split("/")[2]).split(".")[0])
        name = name.replace("-", " ").replace("_", " ").title()
    key, status, det = scan.add_company(name, url, origin="user", reactivate=True)
    if status == "exists":
        _reply("I already watch <b>%s</b>." % esc(name))
        return
    if not det:
        _reply("Saved <b>%s</b>, but I cannot read this site automatically yet, so it is on the /todo list. "
               "If the company has a Greenhouse, Lever, Ashby or Comeet jobs page, send me that link instead." % esc(name))
        return
    row = store.companies("key=?", (key,))[0]
    k, jobs, err, new_extra = scan._fetch_company(row)
    if new_extra is not None:
        store.db().execute("UPDATE companies SET extra=? WHERE key=?", (json.dumps(new_extra), key))
    if jobs is None:
        _reply("Added <b>%s</b>, but the first read failed (%s). I will keep trying every scan." % (
            esc(name), esc(clip(net.redact(err or ""), 120))))
        return
    cfg = config.settings()
    new = sum(1 for j in jobs if scan.ingest(j, "company", name, key, backlog=True, cfg=cfg))
    store.db().execute("UPDATE companies SET status='ok', fails=0, last_ok=?, last_try=?, jobs_open=? WHERE key=?",
                       (store.now(), store.now(), len(jobs), key))
    _reply("✅ Now watching <b>%s</b>%s: %d open jobs found, %d to read. Matches from the jobs already open "
           "come in the next scan; new ones every 30 minutes." % (
               esc(name), " (found its job system on the page you sent)" if found_via else "", len(jobs), new))
    scan_now.set()


def cmd_remove(arg: str) -> None:
    arg = arg.strip()
    if not arg:
        _reply("Send it like this: <code>/remove Company name</code>")
        return
    rows = store.companies("status!='removed' AND name LIKE ?", ("%" + arg + "%",))
    exact = [r for r in rows if r["name"].lower() == arg.lower()]
    rows = exact or rows
    if not rows:
        _reply("No company matches “%s”." % esc(arg))
    elif len(rows) > 1:
        _reply("Several match. Be more exact:\n" + "\n".join("• " + esc(r["name"]) for r in rows[:20]))
    else:
        _confirm("remove_company", {"key": rows[0]["key"], "name": rows[0]["name"]},
                 "Stop watching <b>%s</b>?" % esc(rows[0]["name"]))


def cmd_status() -> None:
    c = notify.company_counts()
    last = store.kv_get("last_scan") or {}
    con = store.db()
    waiting = con.execute("SELECT COUNT(*) AS n FROM jobs WHERE state='pending'").fetchone()["n"]
    total = con.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]
    day = con.execute("SELECT tier, COUNT(*) AS n FROM jobs WHERE state='scored' AND scored_at>? GROUP BY tier",
                      (store.now() - 86400,)).fetchall()
    visited = con.execute("SELECT SUM(visited) AS v, COUNT(*) AS n FROM dir_boards").fetchone()
    cfg = config.settings()
    when = datetime.fromtimestamp(last["at"]).strftime("%a %H:%M") if last.get("at") else "not yet"
    model = (store.kv_get("ai_model") or {}).get("name", "not chosen yet")
    out = ["🩺 <b>Status</b>",
           "Last scan: %s%s" % (when, " (took %ds)" % last["seconds"] if last.get("seconds") is not None else ""),
           "Companies: %d working, %d not read yet, %d not working, %d not connected" % (
               c["ok"], c["new"], c["failing"], c["unsupported"]),
           "Open directory: %s of %s boards visited so far" % (format(visited["v"] or 0, ","), format(visited["n"] or 0, ",")),
           "Jobs seen: %s · waiting to be read: %d" % (format(total, ","), waiting),
           "Last 24 hours: " + (", ".join("%d %s" % (r["n"], match.TIER_LABEL.get(r["tier"], r["tier"]).lower())
                                          for r in day) or "nothing scored"),
           "AI today: %s" % (", ".join("%s %d" % (ai.label(n), k) for n, k in ai.used_today().items()) or "no calls yet"),
           "AI providers, in order: %s" % ", ".join(
               ai.label(n) + (" (%s)" % esc(model) if n == "gemini" and model else "")
               + (" — resting %d min" % (ai.resting(n) // 60 + 1) if ai.resting(n) else "") for n in ai.chain()),
           "Postings read at the same time: up to %d (each free provider reads its own; the paid one only when they cannot)" % len(ai.readers()),
           "Paid AI use today: about $%.2f of the $%.2f daily budget" % (ai.spent_today(), float(cfg["ai_daily_usd"])),
           "Summary time: %s · scans every %d minutes" % (cfg["summary_time"], cfg["scan_minutes"])]
    _reply("\n".join(out))


def cmd_cv() -> None:
    files = sorted(config.CV_DIR.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        _reply("I have no CV file saved yet. Send me one (PDF or Word).")
        return
    telegram.send_document(files[0].name, files[0].read_bytes(), "Your CV as last uploaded.")


# ---------------------------------------------------------------- pasted job

def score_pasted(text: str) -> None:
    cfg = config.settings()
    try:
        analysis = ai.analyze_job(profile.to_prompt(profile.current()), {"description": text})
    except ai.AIError as e:
        _reply("I could not read that job right now: %s" % esc(str(e)))
        return
    d = match.decide(analysis, cfg)
    uid = "pasted:%s" % uuid.uuid4().hex[:12]
    store.insert_job({
        "uid": uid, "kind": "pasted", "company": analysis.get("company") or "", "company_key": "pasted",
        "title": analysis.get("title") or "Pasted job", "location": analysis.get("location_note") or "",
        "loc_class": "", "url": (URL_RE.search(text) or [""])[0] if URL_RE.search(text) else "",
        "posted_at": None, "first_seen": store.now(), "description": text[:12000], "dept": "", "backlog": 0,
        "state": "scored", "priority": 0, "decided_by": "ai", "tier": d["tier"], "score": d["score"],
        "reason": d["reason"], "analysis": json.dumps({"analysis": analysis, "decision": d}, ensure_ascii=False),
        "fingerprint": "pasted", "scored_at": store.now()})
    store.update_job(uid, summary_at=store.now(), alerted_at=store.now())   # already shown: keep it out of the summary
    row = store.job(uid)
    verdict = {"strong": "Apply. This is a strong match.", "try": "Worth applying; the gap is small.",
               "unclear": "Could fit, but the posting does not state years. Check before applying.",
               "rejected": "By your rules I would skip this one.",
               "irrelevant": "This does not look like a software job."}[d["tier"]]
    _reply(notify.card(row) + "\n\n<b>%s</b>" % verdict)


# ---------------------------------------------------------------- profile changes

def propose_profile_edit(text: str) -> None:
    cur = profile.current()
    try:
        res = ai.interpret(profile.to_prompt(cur), text)
    except ai.AIError as e:
        _reply("I could not process that right now: %s\nCommands still work: /help" % esc(str(e)))
        return
    ops = res.get("ops") if isinstance(res.get("ops"), list) else []
    if res.get("intent") != "profile_edit" or not ops:
        _reply(esc(res.get("reply") or "I did not understand. See /help."))
        return
    new, done = profile.apply_ops(cur, ops)
    if not done:
        _reply("I understood a profile change, but nothing would actually change. See /profile.")
        return
    _confirm("profile_ops", {"ops": ops, "note": "; ".join(done)[:300]},
             "Change your profile?\n" + "\n".join("• " + esc(x) for x in done))


def handle_document(doc: dict) -> None:
    name = doc.get("file_name") or "cv"
    mime = doc.get("mime_type") or ""
    low = name.lower()
    if not (low.endswith((".pdf", ".docx", ".txt")) or "pdf" in mime):
        _reply("Send your CV as a PDF, Word (.docx) or text file.")
        return
    _reply("Reading your CV…")
    try:
        data = telegram.download(doc["file_id"])
        if low.endswith(".pdf") or "pdf" in mime:
            parsed = ai.parse_cv(pdf=data)
        elif low.endswith(".docx"):
            parsed = ai.parse_cv(text=_docx_text(data))
        else:
            parsed = ai.parse_cv(text=data.decode("utf-8", "replace"))
    except (ai.AIError, telegram.TelegramError, ConnectionError, zipfile.BadZipFile, KeyError) as e:
        _reply("I could not read that file: %s" % esc(str(e)))
        return
    cur = profile.current()
    new = profile.normalise(parsed)
    new["notes"] = cur.get("notes") or []        # notes you added by hand stay
    for s in (cur.get("skills") or {}).get("learning", []):
        if s not in profile.all_skills(new):
            new["skills"]["learning"].append(s)
    changes = profile.diff(cur, new)
    if not changes:
        _reply("I read the CV and found no differences from your current profile. Nothing changed.")
        return
    tmp = config.CV_DIR / (".incoming-" + re.sub(r"[^\w. -]", "_", name))
    tmp.write_bytes(data)
    _confirm("profile_replace", {"profile": new, "file": tmp.name, "name": re.sub(r"[^\w. -]", "_", name)},
             "<b>Your new CV changes this:</b>\n" + "\n".join("• " + esc(clip(x, 400)) for x in changes),
             yes="Save", no="Cancel")


def _after_profile_change() -> str:
    n = scan.rescore_after_profile_change()
    scan_now.set()
    return ("\nI am re-checking %d recent jobs with the new profile." % n) if n else ""


# ---------------------------------------------------------------- confirmations

def handle_callback(cb: dict) -> None:
    data = cb.get("data") or ""
    msg = cb.get("message") or {}
    m = re.match(r"^(ok|no):(\d+)$", data)
    if not m:
        telegram.answer_callback(cb["id"])
        return
    item = store.take_pending(int(m.group(2)))
    if item is None:
        telegram.answer_callback(cb["id"], "This was already answered.")
        return
    kind, payload = item
    if m.group(1) == "no":
        if kind == "profile_replace":
            try:
                (config.CV_DIR / payload["file"]).unlink()
            except OSError:
                pass
        telegram.answer_callback(cb["id"], "Cancelled")
        telegram.edit(msg.get("message_id"), "Cancelled. Nothing changed.")
        return
    telegram.answer_callback(cb["id"], "Done")
    if kind == "profile_ops":
        new, done = profile.apply_ops(profile.current(), payload["ops"])
        profile.save(new, payload.get("note") or "edit")
        telegram.edit(msg.get("message_id"), "✅ Profile updated:\n" + "\n".join("• " + esc(x) for x in done)
                      + _after_profile_change()
                      + "\n\nRemember to make the same change in your real CV file. /undo reverses this.")
    elif kind == "profile_replace":
        profile.save(payload["profile"], "New CV: " + payload["name"])
        try:
            (config.CV_DIR / payload["file"]).rename(config.CV_DIR / payload["name"])
        except OSError:
            pass
        telegram.edit(msg.get("message_id"), "✅ Saved your new CV and updated the profile."
                      + _after_profile_change() + "\n/profile shows it · /undo reverses this.")
    elif kind == "remove_company":
        store.db().execute("UPDATE companies SET status='removed' WHERE key=?", (payload["key"],))
        telegram.edit(msg.get("message_id"), "Stopped watching <b>%s</b>. Add it again any time with /add."
                      % esc(payload["name"]))


# ---------------------------------------------------------------- entry point

def handle_message(msg: dict) -> None:
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if msg.get("document"):
        handle_document(msg["document"])
        return
    if not text:
        _reply("Send text, a command or a CV file. /help")
        return
    if text.startswith("/"):
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd in ("/start", "/help"):
            _reply(HELP.format(summary=config.settings()["summary_time"]))
        elif cmd == "/links":
            _reply(notify.links_text())
        elif cmd == "/todo":
            _reply(notify.todo_text())
        elif cmd.replace("-", "_") in ("/not_included", "/job_list_not_included", "/notincluded"):
            _reply(notify.not_included_text())
        elif cmd == "/profile":
            _reply(profile.to_message(profile.current()))
        elif cmd == "/undo":
            note = profile.undo()
            _reply(("Reversed: %s%s" % (esc(note), _after_profile_change())) if note else "Nothing to undo.")
        elif cmd == "/cv":
            cmd_cv()
        elif cmd == "/companies":
            cmd_companies(arg)
        elif cmd == "/add":
            cmd_add(arg)
        elif cmd == "/remove":
            cmd_remove(arg)
        elif cmd == "/status":
            cmd_status()
        elif cmd == "/scan":
            scan_now.set()
            _reply("Checking now. Strong matches arrive as they are found.")
        elif cmd == "/summary":
            notify.send_summary()
        elif cmd == "/job":
            if len(arg.strip()) < 80:
                _reply("Paste the full job description after /job (or just paste it without any command).")
            else:
                score_pasted(arg)
        else:
            _reply("I do not know that command. /help")
        return
    if len(text) >= 350 or text.count("\n") >= 6:
        score_pasted(text)
    elif URL_RE.fullmatch(text):
        _reply("To watch a company: <code>/add %s</code>\nTo score one job: paste the job's text here "
               "(I do not open links to sites like LinkedIn or Indeed, they forbid bots)." % esc(text))
    else:
        propose_profile_edit(text)


def handle_update(upd: dict) -> None:
    owner = telegram.chat_id()
    if "callback_query" in upd:
        cb = upd["callback_query"]
        if owner and (cb.get("message") or {}).get("chat", {}).get("id") == owner:
            handle_callback(cb)
        return
    msg = upd.get("message")
    if not msg or not owner or (msg.get("chat") or {}).get("id") != owner:
        return                                   # only the owner registered during setup is answered
    try:
        handle_message(msg)
    except Exception as e:                       # noqa: BLE001 - never let one message stop the bot
        log.exception("message failed")
        try:
            _reply("Something went wrong with that: %s" % esc(clip(net.redact(str(e)), 200)))
        except Exception:                        # noqa: BLE001
            pass
