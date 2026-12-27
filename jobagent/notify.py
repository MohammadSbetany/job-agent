"""Everything the bot sends on its own: strong-match alerts, the daily summary, health alerts."""
from __future__ import annotations

import threading
import json
import logging
from datetime import date, datetime

from . import config, store, telegram
from .match import TIER_LABEL
from .text import clip, esc

log = logging.getLogger("jobagent")
ICON = {"strong": "🟢", "try": "🟡", "unclear": "⚪", "rejected": "🔴", "irrelevant": "⚫"}


def _decision(row) -> dict:
    try:
        return json.loads(row["analysis"] or "{}")
    except ValueError:
        return {}


def _where(row) -> str:
    bits = [row["company"] or "", row["location"] or ""]
    return " · ".join(esc(clip(b, 60)) for b in bits if b)


def _link(row) -> str:
    title = esc(clip(row["title"] or "(no title)", 90))
    return '<a href="%s">%s</a>' % (esc(row["url"]), title) if row["url"] else title


def when(row, short: bool = False) -> str:
    """The job's announcement date as the source gives it ("" when the source gives none)."""
    ts = row["posted_at"]
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    days = (date.today() - d.date()).days
    label = "updated" if row["posted_kind"] == "updated" else "posted"
    if short:
        return "%s %s" % (label, d.strftime("%d %b"))
    ago = "today" if days <= 0 else "yesterday" if days == 1 else "%d days ago" % days
    return "%s %s · %s" % (label.capitalize(), d.strftime("%d %b %Y"), ago)


def card(row, header: str = None) -> str:
    """Full message for one job."""
    res = _decision(row)
    d = res.get("decision") or {}
    a = res.get("analysis") or {}
    tier = row["tier"] or d.get("tier") or "unclear"
    lines = [header or "%s <b>%s · %s%%</b>" % (ICON.get(tier, ""), TIER_LABEL.get(tier, tier), row["score"] or 0)]
    lines.append("<b>%s</b>" % _link(row))
    if _where(row):
        lines.append(_where(row))
    if when(row):
        lines.append("📅 " + when(row))
    elif row["kind"] != "pasted":
        lines.append("📅 The site gives no date · found %s" % datetime.fromtimestamp(row["first_seen"]).strftime("%d %b %Y"))
    lines.append(esc(row["reason"] or d.get("reason") or ""))
    if d.get("have"):
        lines.append("✅ " + esc(", ".join(d["have"][:8])) + (" +%d" % (len(d["have"]) - 8) if len(d["have"]) > 8 else ""))
    if d.get("partial"):
        lines.append("➖ partly: " + esc(", ".join(d["partial"][:5])))
    if d.get("missing"):
        lines.append("❌ missing: " + esc(", ".join(d["missing"][:6])))
    if d.get("nice_missing"):
        lines.append("💡 nice to have: " + esc(", ".join(d["nice_missing"][:4])))
    for f in d.get("flags") or []:
        lines.append("⚠️ " + esc(f))
    if a.get("years_evidence"):
        lines.append("<i>“%s”</i>" % esc(clip(a["years_evidence"], 120)))
    if a.get("summary"):
        lines.append("<i>%s</i>" % esc(clip(a["summary"], 200)))
    if row["kind"] == "himalayas":
        lines.append('via <a href="https://himalayas.app">Himalayas</a>')
    return "\n".join(l for l in lines if l)


def line(row, with_reason: bool = True) -> str:
    """One compact entry for lists."""
    out = "%s — %s" % (_link(row), _where(row))
    if when(row, short=True):
        out += " · 📅 " + when(row, short=True)
    if with_reason and row["reason"]:
        d = (_decision(row).get("decision") or {})
        extra = ""
        if d.get("missing") and row["tier"] != "rejected":
            extra = " · missing: " + esc(", ".join(d["missing"][:3]))
        flags = "".join(" ⚠️ " + esc(f) for f in (d.get("flags") or [])[:2])
        out += "\n   <i>%s%s</i>%s" % (esc(row["reason"]), extra, flags)
    return out


# ---------------------------------------------------------------- strong matches

def send_strong(row) -> None:
    try:
        telegram.send("🔔 New job for you\n" + card(row))
        store.update_job(row["uid"], alerted_at=store.now())
    except Exception as e:                       # noqa: BLE001 - try again next scan
        log.warning("could not send alert: %s", e)


def send_backlog_strong(rows: list) -> None:
    """Strong matches that were already open when a company was first read: one grouped message."""
    try:
        for i in range(0, len(rows), 6):
            chunk = rows[i:i + 6]
            head = "📦 <b>Already-open jobs that match you</b> (found on the first read of these companies)\n"
            telegram.send(head + "\n\n".join(card(r) for r in chunk))
            for r in chunk:
                store.update_job(r["uid"], alerted_at=store.now())
    except Exception as e:                       # noqa: BLE001
        log.warning("could not send backlog matches: %s", e)


def resend_unsent_strong() -> int:
    """Alerts that failed earlier (no network at that moment) go out on the next scan."""
    rows = store.db().execute("SELECT * FROM jobs WHERE tier='strong' AND state='scored' AND alerted_at IS NULL "
                              "AND scored_at>?", (store.now() - 3 * 86400,)).fetchall()
    for r in rows:
        send_strong(r)
    return len(rows)


# ---------------------------------------------------------------- health

_alert_lock = threading.Lock()


def alert_once(key: str, text: str, hours: int = 24) -> None:
    with _alert_lock:                            # several readers may notice the same thing at the same moment
        last = store.kv_get("alert:" + key, 0) or 0
        if store.now() - last < hours * 3600:
            return
        try:
            telegram.send(text)
            store.kv_set("alert:" + key, store.now())
        except Exception as e:                   # noqa: BLE001
            log.warning("could not send health alert: %s", e)


def health_alerts(cfg: dict) -> None:
    rows = store.companies("status='failing' AND alerted=0")
    if not rows:
        return
    names = ", ".join(esc(r["name"]) for r in rows[:15]) + (" and %d more" % (len(rows) - 15) if len(rows) > 15 else "")
    try:
        telegram.send("⚠️ <b>%d company page%s cannot be read</b>: %s\nI keep trying every scan and will not "
                      "alert again unless it changes. See /companies." % (len(rows), "" if len(rows) == 1 else "s", names),
                      silent=True)
        store.db().execute("UPDATE companies SET alerted=1 WHERE status='failing'")
    except Exception as e:                       # noqa: BLE001
        log.warning("could not send health alert: %s", e)


# ---------------------------------------------------------------- links (one place for everything)

def company_counts() -> dict:
    c = {"ok": 0, "new": 0, "failing": 0, "unsupported": 0}
    for r in store.db().execute("SELECT status, COUNT(*) AS n FROM companies WHERE status!='removed' GROUP BY status"):
        c[r["status"]] = r["n"]
    c["reading"] = c["ok"] + c["new"]
    return c


def links_text() -> str:
    c = company_counts()
    boards = store.db().execute("SELECT COUNT(*) AS n FROM dir_boards").fetchone()["n"] or 13152
    return "\n".join([
        "🔗 <b>All your job-search places</b>",
        "",
        "<b>Checked for you, every 30 minutes</b>",
        "• %d company career pages — /companies" % c["reading"],
        "• Open directory of %s company job boards (Israel + remote)" % format(boards, ","),
        '• <a href="https://himalayas.app/jobs">Himalayas</a>: remote jobs open to Israel',
        ('• <a href="https://startup.jobs/">Startup Jobs</a>: startup jobs in Israel and remote, last 14 days'
         if store.companies("ats='startupjobs' AND status IN ('new','ok')") else
         '• <a href="https://startup.jobs/">Startup Jobs</a>: being connected (open it by hand until then)'),
        '• <a href="https://hujicareer.co.il/jobs/">HUJI Career</a>: the Hebrew University job board',
        '• <a href="https://merkava.mrp.gov.il/giusp/index.html#/">Civil Service</a>: open government tenders',
        "",
        "<b>By hand</b> (these sites do not allow bots)",
        "1. <b>Paste a job here.</b> Copy any job description into this chat and I score it with the same rules.",
        "2. <b>Turn on the sites' own alerts</b>, then paste anything interesting:",
        '   • <a href="https://www.linkedin.com/jobs/search/?keywords=software&amp;location=Israel">LinkedIn jobs</a>',
        '   • <a href="https://il.indeed.com/jobs?q=software">Indeed Israel</a>',
        '   • <a href="https://www.glassdoor.com/Job/index.htm">Glassdoor</a>',
        '   • <a href="https://hiremetech.com/en-il/jobs-app/">HireMe</a>',
        '3. <b>Indeed through Claude</b> (official connection): <a href="https://docs.indeed.com/mcp">docs.indeed.com/mcp</a>',
        '4. <b>HireMe through an AI assistant</b> (its official connection, needs your HireMe sign-in): '
        '<a href="https://hiremetech.com/en-il/terms-of-service/">terms, section 7A</a>',
        "",
        "<b>Not included</b> — full list with links and reasons: /not_included",
        "• %d companies and job sites that cannot be read, or are still being connected" % (c["unsupported"] + c["failing"] + len(NOT_INCLUDED_SITES) + len(SITES_PENDING)),
        "",
        'Company list by <a href="https://www.shaharpolak.com/who-is-hiring">Shahar Polak</a> · '
        'directory by <a href="https://github.com/career-ops-hq/career-ops">career-ops</a> (CC BY 4.0)',
    ])


def todo_text() -> str:
    rows = store.companies("status IN ('unsupported','failing')")
    names = [r["name"] for r in rows]
    out = [
        "🧩 <b>Not connected yet</b>",
        "",
        '1. <a href="https://hiremetech.com/en-il/jobs-app/">HireMe</a>: only through an AI assistant, with your HireMe sign-in.',
        '2. <a href="https://www.alljobs.co.il/">AllJobs</a>: shows a browser check to automated readers.',
        '3. <a href="https://docs.indeed.com/mcp">Indeed through Claude</a>: works only inside Claude, with an Indeed sign-in.',
        "4. <b>%d company sites</b> not read (I keep trying the open ones by myself; /not_included shows the final ones):" % len(names),
        esc(", ".join(names[:120])) + (" … +%d" % (len(names) - 120) if len(names) > 120 else ""),
        "",
        "Until then, open these by hand and paste any job that looks good.",
    ]
    return "\n".join(out)


NOT_INCLUDED_SITES = [
    ("LinkedIn", "https://www.linkedin.com/jobs/search/?keywords=software&location=Israel", "its terms forbid bots"),
    ("Indeed Israel", "https://il.indeed.com/jobs?q=software",
     "its terms forbid bots; its official connection works only inside Claude, with an Indeed sign-in"),
    ("Glassdoor", "https://www.glassdoor.com/Job/index.htm", "blocks automated readers"),
    ("Drushim", "https://www.drushim.co.il/", "its terms forbid collecting jobs with automated software"),
    ("AllJobs", "https://www.alljobs.co.il/", "every search page and job page shows a browser check to automated readers"),
    ("HireMe", "https://hiremetech.com/en-il/jobs-app/",
     "its terms forbid bots; its official connection works only through an AI assistant, with your HireMe sign-in"),
]
SITES_PENDING = []                        # still being tried: not listed until every way has failed


def not_included_text() -> str:
    """Job sites and companies the agent cannot read, each with its link and the reason.

    A company appears here only when every way of reading it was tried and failed (final=1)."""
    rows = store.companies("status='unsupported' AND final=1")
    trying = store.companies("status IN ('unsupported','failing') AND COALESCE(final,0)=0")
    out = ["🚫 <b>Not included</b> — open these by hand, and paste any job that looks good", "",
           "<b>Job sites (%d)</b>" % len(NOT_INCLUDED_SITES)]
    out += ['• <a href="%s">%s</a> — %s' % (esc(url), esc(name), esc(why)) for name, url, why in NOT_INCLUDED_SITES]
    out += ["", "<b>Companies (%d)</b>" % len(rows)]
    for r in rows:
        out.append('• <a href="%s">%s</a> — %s' % (esc(r["url"] or ""), esc(r["name"]),
                                                   esc(r["note"] or "every way of reading it failed")))
    if trying or SITES_PENDING:
        names = [r["name"] for r in trying] + list(SITES_PENDING)
        out += ["", "⏳ <b>Still being connected (%d)</b> — not listed above until every way has been tried:" % len(names),
                esc(", ".join(names))]
    out += ["", "Everything that IS included: /links and /companies"]
    return "\n".join(out)


# ---------------------------------------------------------------- daily summary

def _full_report(sections: list, skipped: dict, day: str) -> bytes:
    """An HTML file with every job, for when the message would be too long."""
    h = ["<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
         "<title>Job summary %s</title>" % day,
         "<style>body{font:15px/1.5 -apple-system,Segoe UI,sans-serif;max-width:860px;margin:24px auto;padding:0 14px}"
         "h2{margin-top:28px;border-bottom:1px solid #ddd}li{margin:9px 0}small{color:#555}"
         "@media(prefers-color-scheme:dark){body{background:#111;color:#eee}small{color:#aaa}a{color:#8ab4f8}}</style>",
         "<h1>Job summary · %s</h1>" % day]
    for title, rows in sections:
        if not rows:
            continue
        h.append("<h2>%s (%d)</h2><ol>" % (esc(title), len(rows)))
        for r in rows:
            d = (_decision(r).get("decision") or {})
            miss = " · missing: " + esc(", ".join(d["missing"][:6])) if d.get("missing") else ""
            h.append("<li><a href='%s'>%s</a> — %s<br><small>%s%s%% · %s%s</small></li>" % (
                esc(r["url"]), esc(r["title"]), _where(r), (when(r) + " · ") if when(r) else "",
                r["score"] or 0, esc(r["reason"] or ""), miss))
        h.append("</ol>")
    h.append("<p><small>Skipped without reading: %s</small></p>" % esc(
        ", ".join("%d %s" % (n, k) for k, n in skipped.items()) or "none"))
    return "\n".join(h).encode("utf-8")


def build_summary(since: int = None) -> dict:
    """Collect what the next summary would contain (does not mark anything as sent)."""
    con = store.db()
    rows = con.execute("SELECT * FROM jobs WHERE state='scored' AND summary_at IS NULL "
                       "ORDER BY score DESC, scored_at DESC").fetchall()
    by = {"strong": [], "try": [], "unclear": [], "rejected": [], "irrelevant": []}
    for r in rows:
        by.setdefault(r["tier"] or "rejected", []).append(r)
    since = since if since is not None else (store.kv_get("last_summary_at", 0) or 0)
    skipped = {}
    for r in con.execute("SELECT skip_reason, COUNT(*) AS n FROM jobs WHERE state='skipped' AND first_seen>? "
                         "GROUP BY skip_reason", (since,)):
        skipped[r["skip_reason"] or "other"] = r["n"]
    waiting = con.execute("SELECT COUNT(*) AS n FROM jobs WHERE state='pending'").fetchone()["n"]
    return {"by": by, "skipped": skipped, "waiting": waiting, "uids": [r["uid"] for r in rows]}


def send_summary(mark: bool = True) -> bool:
    cfg = config.settings()
    cap = int(cfg["summary_max_per_section"])
    s = build_summary()
    by = s["by"]
    day = datetime.now().strftime("%a %d %b")
    c = company_counts()
    msg = ["📋 <b>Daily summary · %s</b>" % day,
           "Reading %d companies%s" % (c["reading"], " · %d not working" % c["failing"] if c["failing"] else "")]
    total = len(by["strong"]) + len(by["try"]) + len(by["unclear"]) + len(by["rejected"])
    truncated = False
    if total == 0:
        msg.append("\nNo new software jobs in the last 24 hours.")
    sections = [("strong", "🟢 <b>Strong matches</b> (%d) — sent to you when found"),
                ("try", "🟡 <b>Worth a try</b> (%d)"),
                ("unclear", "⚪ <b>Years not stated</b> (%d) — check before applying"),
                ("rejected", "🔴 <b>Rejected</b> (%d) — closest first")]
    for tier, title in sections:
        rows = by[tier]
        if not rows:
            continue
        msg.append("")
        msg.append(title % len(rows))
        limit = cap if tier != "strong" else 30
        for i, r in enumerate(rows[:limit], 1):
            msg.append("%d. %s" % (i, line(r, with_reason=(tier != "strong"))))
        if len(rows) > limit:
            truncated = True
            msg.append("… and %d more in the attached file" % (len(rows) - limit))
    foot = []
    if s["skipped"]:
        foot.append("Skipped without reading: " + ", ".join("%d %s" % (n, k) for k, n in sorted(s["skipped"].items())))
    if by["irrelevant"]:
        foot.append("%d more turned out not to be software jobs" % len(by["irrelevant"]))
    if s["waiting"]:
        foot.append("⏳ %d jobs are still waiting to be read (AI limit); they follow in the next scans" % s["waiting"])
    failing = store.companies("status='failing'")
    if failing:
        foot.append("⚠️ Not working: " + esc(", ".join(r["name"] for r in failing[:12])) + " (/companies)")
    if foot:
        msg.append("")
        msg.extend(foot)
    msg.append("")
    if date.today().weekday() == 6:              # Sunday: the full checklist of places to look by hand
        msg.append(links_text())
    else:
        msg.append("🔗 Places to check by hand and what is still to add: /links")
    telegram.send("\n".join(msg))
    if truncated:
        report = _full_report([("Strong matches", by["strong"]), ("Worth a try", by["try"]),
                               ("Years not stated", by["unclear"]), ("Rejected", by["rejected"])],
                              s["skipped"], day)
        try:
            telegram.send_document("job-summary-%s.html" % date.today().isoformat(), report,
                                   "Full list for today: open it to see every job with its reason.")
        except Exception as e:                   # noqa: BLE001
            log.warning("could not send the full report: %s", e)
    if mark:
        now = store.now()
        con = store.db()
        for i in range(0, len(s["uids"]), 400):
            chunk = s["uids"][i:i + 400]
            con.execute("UPDATE jobs SET summary_at=? WHERE uid IN (%s)" % ",".join("?" * len(chunk)), [now] + chunk)
        store.kv_set("last_summary_at", now)
        store.kv_set("last_summary_date", date.today().isoformat())
    return True
