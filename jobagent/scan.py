"""One scan: read the sources, filter cheaply, score with AI, alert on strong matches."""
from __future__ import annotations

import gzip
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import ai, config, match, net, notify, profile, sources, store
from .text import (classify_location, entry_title, norm, rule_min_years, senior_title, strong_tech_title,
                   title_class)

log = logging.getLogger("jobagent")

# Companies I found for you that are not on Shahar Polak's list
EXTRA_COMPANIES = [
    ("Nanit", "https://job-boards.greenhouse.io/nanit"),
    ("Yotpo", "https://job-boards.greenhouse.io/yotpo"),
    ("Cymulate", "https://job-boards.greenhouse.io/cymulate"),
    ("Via", "https://job-boards.greenhouse.io/via"),
    ("Lightrun", "https://job-boards.greenhouse.io/lightrun"),
    ("Snyk", "https://jobs.ashbyhq.com/Snyk"),
    ("WalkMe", "https://jobs.lever.co/walkme"),
]
ATS_LINK = re.compile(
    r"https?://(?:job-boards(?:\.eu)?\.greenhouse\.io|boards(?:\.eu)?\.greenhouse\.io|jobs(?:\.eu)?\.lever\.co|"
    r"jobs\.ashbyhq\.com|www\.comeet\.com/jobs)/[^\s\"'<>\\)]+", re.I)


# ---------------------------------------------------------------- companies

def site_key(url: str, name: str) -> dict:
    """Identity for a company whose site we cannot read yet."""
    try:
        u = urlparse(url or "")
        ident = (u.hostname or "") + u.path.rstrip("/")
    except ValueError:
        ident = ""
    return {"ats": "", "board": "", "region": "", "name_key": ident.lower() or norm(name)}


def add_company(name: str, url: str, origin: str = "user", reactivate: bool = False,
                display_url: str = "") -> tuple:
    """Add one company by its careers link. Returns (key, status, detection)."""
    det = sources.detect(url) or sources.detect_more(url)
    if det:
        human = sources.public_url(det["ats"], det["board"], det["region"], det["extra"]) or display_url \
            or net.redact(url)
        key, status = store.upsert_company(name, human, det, origin, reactivate)
        return key, status, det
    ident = site_key(url, name)["name_key"]
    key = "site:" + ident
    row = store.db().execute("SELECT status FROM companies WHERE key=?", (key,)).fetchone()
    if row:
        if row["status"] == "removed" and reactivate:
            store.db().execute("UPDATE companies SET status='unsupported' WHERE key=?", (key,))
            return key, "restored", None
        return key, "exists", None
    store.db().execute(
        "INSERT INTO companies(key,name,url,ats,board,region,origin,status,added_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (key, name, display_url or url, "", "", "", origin, "unsupported", store.now()))
    return key, "unsupported", None


def discover_ats(url: str):
    """Look on a company's own careers page for a link to a job system we can read."""
    try:
        html = net.get_text(url, timeout=25, retries=1)
    except Exception:
        return None
    for m in ATS_LINK.finditer(html):
        link = m.group(0).rstrip(".,;")
        det = sources.detect(link)
        if det and det["board"].lower() not in ("embed", "js", "css"):
            return link
    m = re.search(r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_.-]+)", html)
    if m:
        return "https://job-boards.greenhouse.io/" + m.group(1)
    return None


def import_company_list(force: bool = False) -> dict:
    """Load Shahar Polak's list (free to use with attribution) plus the extra companies."""
    cfg = config.settings()
    last = store.kv_get("company_list_at", 0) or 0
    if not force and store.now() - last < cfg["company_list_refresh_days"] * 86400:
        return {}
    stats = {"added": 0, "unsupported": 0, "exists": 0}
    for name, url in EXTRA_COMPANIES:            # these do not depend on the list being reachable
        _, status, _ = add_company(name, url, origin="extra")
        stats[status if status in stats else "exists"] += 1
    data = net.get_json(cfg["company_list_url"], timeout=60)
    for c in data.get("companies", []) if isinstance(data, dict) else []:
        name = (c.get("name") or "").strip()
        url = c.get("sourceUrl") or c.get("careersUrl") or ""
        if not name or not url:
            continue
        if store.companies("name=?", (name,)):
            stats["exists"] += 1                  # already known (connected another way, not included, or removed by you)
            continue
        _, status, det = add_company(name, url, origin="shaharpolak", display_url=c.get("careersUrl") or "")
        stats[status if status in stats else "exists"] += 1
    store.kv_set("company_list_at", store.now())
    store.kv_set("company_list_meta", {"updatedAt": data.get("updatedAt") if isinstance(data, dict) else None})
    log.info("company list: %s", stats)
    return stats


def _fetch_company(row) -> tuple:
    """Network only (runs in a worker thread). Returns (key, jobs|None, error|None, new_extra|None)."""
    extra = json.loads(row["extra"] or "{}")
    new_extra = None
    try:
        if row["ats"] == "comeet" and not extra.get("token"):
            if not extra.get("slug"):
                raise sources.SourceError("comeet: no token and no careers page known")
            extra["token"] = sources.comeet_token(extra["slug"], extra.get("uid") or row["board"])
            new_extra = extra
        try:
            jobs = sources.fetch_board(row["ats"], row["board"], row["region"], extra)
        except net.HttpError as e:
            if row["ats"] == "comeet" and e.status in (400, 401, 403) and extra.get("slug"):
                extra["token"] = sources.comeet_token(extra["slug"], extra.get("uid") or row["board"])
                new_extra = extra
                jobs = sources.fetch_board(row["ats"], row["board"], row["region"], extra)
            else:
                raise
        return row["key"], jobs, None, new_extra
    except ConnectionError as e:
        return row["key"], None, "offline: %s" % e, new_extra
    except net.NotAllowed:
        return row["key"], None, "the site's robots.txt does not allow automated reading", new_extra
    except Exception as e:                       # noqa: BLE001 - one bad company must not stop the scan
        return row["key"], None, "%s" % e, new_extra


def scan_companies(cfg: dict) -> dict:
    rows = store.companies("ats != '' AND status IN ('new','ok','failing')")
    stats = {"companies": len(rows), "ok": 0, "failed": 0, "new_jobs": 0, "offline": False}
    if not rows:
        return stats
    by_key = {r["key"]: r for r in rows}
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_fetch_company, rows))
    offline = sum(1 for _, jobs, err, _ in results if err and err.startswith("offline"))
    if offline > 0.6 * len(results):
        stats["offline"] = True                  # the computer is offline: do not blame the companies
        log.warning("scan skipped: no network")
        return stats
    for key, jobs, err, new_extra in results:
        row = by_key[key]
        if new_extra is not None:
            store.db().execute("UPDATE companies SET extra=? WHERE key=?", (json.dumps(new_extra), key))
        if jobs is None and (err or "").startswith("soft:"):
            continue                              # a passing problem on our side (AI limit): try next scan
        if jobs is None:
            stats["failed"] += 1
            fails = row["fails"] + 1
            status = "failing" if fails >= cfg["fail_alert_after"] else row["status"]
            store.db().execute("UPDATE companies SET fails=?, status=?, last_try=?, last_error=? WHERE key=?",
                               (fails, status, store.now(), net.redact(err or "")[:300], key))
            continue
        stats["ok"] += 1
        first_time = row["last_ok"] is None
        details = 0
        cap = min(int(cfg["details_per_company"]), 12) if row["ats"] == "startupjobs" else int(cfg["details_per_company"])
        for j in jobs:
            if j.get("detail"):
                # this source lists jobs without their text: read the job page only when it is worth it
                if store.job("%s:%s" % (key, j["ext_id"])) is not None:
                    continue
                where = classify_location(j.get("location") or "", j.get("country") or "", j.get("remote"))
                if where not in ("abroad", "remote_restricted") and title_class(j.get("title") or "", j.get("dept") or "") != "nontech":
                    if details >= cap:
                        continue                  # the rest next scan
                    try:
                        sources.fetch_detail(j)
                        details += 1
                    except Exception as e:        # noqa: BLE001
                        refused = isinstance(e, net.NotAllowed) or (isinstance(e, net.HttpError) and e.status in (401, 403, 404, 406, 410))
                        if not refused and isinstance(e, net.HttpError) and (e.status == 429 or e.security_check):
                            fkey = "detailfail:%s:%s" % (key, j["ext_id"])
                            n = int(store.kv_get(fkey, 0) or 0) + 1
                            store.kv_set(fkey, n)
                            refused = n >= 4      # turned away on four separate scans: stop asking
                            details = cap         # the site asks for a pause: no more of its job pages in this scan
                        if not refused:           # a passing problem: try this job again next scan
                            log.warning("job page failed for %s: %s", row["name"], net.redact(str(e))[:160])
                            continue
                        details += 1
                        j.pop("detail", None)
                    if len((j.get("description") or "").strip()) < 80:
                        # the job page cannot be read: keep the job with what the list said about it
                        j["description"] = (j.get("teaser") or "").strip()
                        j["title_only"] = len(j["description"]) < 150
                else:
                    j.pop("detail", None)
            if ingest(j, "company", j.get("company") or row["name"], key, backlog=first_time, cfg=cfg):
                stats["new_jobs"] += 1
        store.db().execute(
            "UPDATE companies SET status='ok', fails=0, alerted=0, last_ok=?, last_try=?, last_error=NULL, "
            "jobs_open=? WHERE key=?", (store.now(), store.now(), len(jobs), key))
    return stats


# ---------------------------------------------------------------- ingest (cheap rules, no AI)

def ingest(j: dict, kind: str, company: str, company_key: str, backlog: bool, cfg: dict) -> bool:
    """Store one job and decide what happens next. Returns True when the job is new."""
    uid = "%s:%s" % (company_key, j["ext_id"])
    if store.job(uid) is not None:
        return False
    title = j.get("title") or ""
    desc = j.get("description") or ""
    loc_class = classify_location(j.get("location") or "", j.get("country") or "", j.get("remote"))
    if j.get("israel_ok") and loc_class in ("remote", "remote_restricted"):
        loc_class = "remote_ok"
    tclass = title_class(title, j.get("dept") or "")
    fresh = bool(j.get("posted_at")) and store.now() - j["posted_at"] < 3 * 86400
    rec = {
        "uid": uid, "kind": kind, "company": company, "company_key": company_key, "title": title,
        "location": j.get("location") or "", "loc_class": loc_class, "url": j.get("url") or "",
        "posted_at": j.get("posted_at"), "posted_kind": j.get("date_kind") or "posted",
        "first_seen": store.now(), "description": desc[:12000],
        "dept": j.get("dept") or "", "backlog": 1 if (backlog and not fresh) else 0, "state": "pending",
        "fingerprint": "%s|%s" % (norm(company), norm(title)),
    }
    senior = senior_title(title)

    def skip(reason):
        rec.update(state="skipped", skip_reason=reason, description="")
        return store.insert_job(rec)

    if loc_class in ("abroad", "remote_restricted"):
        return skip("outside Israel")
    if tclass == "nontech":
        return skip("not software")
    strict = kind != "company" or bool(j.get("strict"))       # job sites: only clear software titles
    if strict and not strong_tech_title(title):
        return skip("not software")
    if strict and senior:
        return skip("senior title")
    if j.get("title_only") and not strong_tech_title(title):
        return skip("not software")
    dup = store.db().execute(
        "SELECT uid FROM jobs WHERE fingerprint=? AND state!='skipped' AND first_seen>? AND "
        "(location=? OR kind!=?) LIMIT 1",
        (rec["fingerprint"], store.now() - 45 * 86400, rec["location"], kind)).fetchone()
    if dup:
        rec["dup_of"] = dup["uid"]
        return skip("duplicate")

    if j.get("title_only"):
        d = match.title_only(senior)
        rec.update(state="scored", decided_by="rule", tier=d["tier"], score=d["score"], reason=d["reason"],
                   description="(Only the title is known: this site's job pages cannot be read automatically. "
                               "Open the link to see the requirements.)",
                   analysis=json.dumps({"decision": d}, ensure_ascii=False), scored_at=store.now())
        return store.insert_job(rec)

    years = rule_min_years(desc)
    if years is not None and years > cfg["max_years"]:
        d = match.rule_reject(years, cfg)
        rec.update(state="scored", decided_by="rule", tier=d["tier"], score=d["score"], reason=d["reason"],
                   analysis=json.dumps({"decision": d}, ensure_ascii=False), scored_at=store.now())
        return store.insert_job(rec)

    base = {"company": 2, "himalayas": 4, "directory": 5}.get(kind, 5)
    if kind == "directory" and loc_class == "israel":
        base = 3
    if rec["backlog"]:
        base += 1
    if senior:
        base += 3
    if entry_title(title):
        base -= 1
    rec["priority"] = base
    return store.insert_job(rec)


# ---------------------------------------------------------------- Himalayas (remote)

def scan_himalayas(cfg: dict) -> dict:
    stats = {"new_jobs": 0, "error": None}
    try:
        jobs = sources.himalayas(int(cfg["himalayas_pages"])) + sources.himalayas(1, "Entry-level")
    except Exception as e:                       # noqa: BLE001
        stats["error"] = str(e)
        log.warning("himalayas failed: %s", e)
        return stats
    first = not store.kv_get("himalayas_seen")
    for j in jobs:
        if ingest(j, "himalayas", j.get("company") or "", "himalayas", backlog=first, cfg=cfg):
            stats["new_jobs"] += 1
    store.kv_set("himalayas_seen", True)
    return stats


# ---------------------------------------------------------------- open directory (13,152 boards)

def load_directory() -> int:
    """Fill the directory table once. Data: career-ops employer registry (CC BY 4.0)."""
    con = store.db()
    if con.execute("SELECT COUNT(*) AS n FROM dir_boards").fetchone()["n"]:
        return 0
    with gzip.open(str(config.PKG / "data" / "directory.json.gz"), "rt", encoding="utf-8") as f:
        rows = json.load(f)
    con.execute("BEGIN")
    n = 0
    for ats, board, region, name in rows:
        region = region if ats == "lever" else ""
        key = store.company_key(ats, board, region)
        cur = con.execute("INSERT OR IGNORE INTO dir_boards(key,ats,board,region,name) VALUES(?,?,?,?,?)",
                          (key, ats, board, region, name))
        n += cur.rowcount
    con.execute("COMMIT")
    return n


def _fetch_dir(row) -> tuple:
    try:
        return row["key"], sources.fetch_board(row["ats"], row["board"], row["region"], content=False), None
    except net.HttpError as e:
        return row["key"], None, "http %s" % e.status
    except ConnectionError:
        return row["key"], None, "offline"
    except Exception as e:                       # noqa: BLE001
        return row["key"], None, str(e)[:80]


def scan_directory(cfg: dict) -> dict:
    stats = {"boards": 0, "new_jobs": 0}
    if not cfg["directory_enabled"]:
        return stats
    load_directory()
    con = store.db()
    watched = {r["key"] for r in store.companies("ats != ''")}
    now = store.now()
    rows = con.execute(
        "SELECT * FROM dir_boards WHERE fails < 3 OR last_try < ? ORDER BY last_try ASC LIMIT ?",
        (now - 14 * 86400, int(cfg["directory_boards_per_scan"]))).fetchall()
    rows = [r for r in rows if r["key"] not in watched]
    stats["boards"] = len(rows)
    if not rows:
        return stats
    by_key = {r["key"]: r for r in rows}
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_fetch_dir, rows))
    if sum(1 for _, _, e in results if e == "offline") > 0.6 * len(results):
        return stats
    max_age = int(cfg["directory_max_age_days"]) * 86400
    for key, jobs, err in results:
        row = by_key[key]
        if jobs is None:
            con.execute("UPDATE dir_boards SET fails=fails+1, last_try=? WHERE key=?", (now, key))
            continue
        for j in jobs:
            if store.job("%s:%s" % (key, j["ext_id"])) is not None:
                continue
            title = j.get("title") or ""
            if not strong_tech_title(title) or senior_title(title):
                continue
            loc = classify_location(j.get("location") or "", j.get("country") or "", j.get("remote"))
            if loc not in ("israel", "remote"):
                continue
            if j.get("posted_at"):
                if now - j["posted_at"] > max_age:
                    continue
            elif not row["visited"]:
                continue                          # age unknown on a first visit: assume it is old
            if row["ats"] == "greenhouse" and not j.get("description"):
                try:
                    j["description"] = sources.greenhouse_job(row["board"], j["ext_id"])
                except Exception:                 # noqa: BLE001
                    continue
            if ingest(j, "directory", row["name"] or row["board"], key, backlog=not row["visited"], cfg=cfg):
                stats["new_jobs"] += 1
        con.execute("UPDATE dir_boards SET fails=0, visited=1, last_try=? WHERE key=?", (now, key))
    return stats


# ---------------------------------------------------------------- scoring

def score_job(row, cfg: dict, profile_text: str) -> dict:
    """AI extraction + fixed rules for one stored job. Returns the decision."""
    analysis = ai.analyze_job(profile_text, dict(row))
    d = match.decide(analysis, cfg, row["loc_class"] or "", israel_ok=(row["loc_class"] == "remote_ok"))
    return {"analysis": analysis, "decision": d}


_score_lock = threading.Lock()      # scanning and reading postings run side by side; only one reader at a time


def score_pending(cfg: dict, limit: int = None) -> dict:
    """Score waiting jobs, most important first. Strong matches are sent at once."""
    if not _score_lock.acquire(blocking=False):
        return {"scored": 0, "strong": 0, "stopped": "another part of the agent is reading the waiting jobs"}
    try:
        return _score_pending(cfg, limit)
    finally:
        _score_lock.release()


def _score_one(row, cfg: dict, ptext: str, stats: dict, backlog_strong: list, lock) -> str:
    """Read one waiting posting. Returns why all reading has to stop for now, or '' to go on."""
    if ai.budget_left() <= 0:
        return ai.limit_reason() or "daily AI limit reached"
    try:
        res = score_job(row, cfg, ptext)
    except ai.AIAuth as e:
        notify.alert_once("ai_auth", "⚠️ <b>The AI key is not working.</b>\n%s\nJobs are waiting to be read. "
                                     "Run <code>python3 -m jobagent setup</code> to fix it." % e)
        store.kv_set("ai_pause_until", store.now() + 1800)
        return str(e)
    except ai.AIQuota as e:
        store.kv_set("ai_pause_until", store.now() + 600)
        if "budget is used up" in str(e):
            notify.alert_once("ai_budget", "💰 <b>Today's AI budget is used up</b> ($%.2f). %d jobs wait and will be read tomorrow.\n"
                              "To change the budget, ask Claude." % (ai.spent_today(), pending_count()), hours=20)
        return str(e)
    except (ai.AIError, ConnectionError, net.HttpError) as e:
        attempts = row["attempts"] + 1
        store.update_job(row["uid"], attempts=attempts, state="error" if attempts >= 3 else "pending")
        log.warning("scoring failed for %s: %s", row["uid"], e)
        return ""
    d = res["decision"]
    was = (row["skip_reason"] or "")
    fields = dict(state="scored", decided_by="ai", tier=d["tier"], score=d["score"], reason=d["reason"],
                  analysis=json.dumps(res, ensure_ascii=False), scored_at=store.now(), skip_reason=None)
    if was.startswith("rescore:"):
        old_tier = was.split(":", 1)[1]
        if old_tier != d["tier"]:
            fields["summary_at"] = None           # the result changed: show it again in the next summary
    store.update_job(row["uid"], **fields)
    strong = d["tier"] == "strong" and not row["alerted_at"]
    fresh = store.job(row["uid"]) if strong else None
    with lock:
        stats["scored"] += 1
        if strong:
            stats["strong"] += 1
            if row["backlog"]:
                backlog_strong.append(fresh)
    if strong and not row["backlog"]:
        notify.send_strong(fresh)
    return ""


def _score_pending(cfg: dict, limit: int = None) -> dict:
    stats = {"scored": 0, "strong": 0, "stopped": None}
    if store.now() < (store.kv_get("ai_pause_until", 0) or 0):
        stats["stopped"] = "paused after an AI limit or key problem"
        return stats
    limit = int(limit if limit is not None else cfg["ai_max_per_scan"])
    rows = store.db().execute(
        "SELECT * FROM jobs WHERE state='pending' ORDER BY priority ASC, first_seen DESC LIMIT ?", (limit,)).fetchall()
    if not rows:
        return stats
    ptext = profile.to_prompt(profile.current())
    backlog_strong, lock, stop = [], threading.Lock(), threading.Event()
    todo = list(rows)                            # most important first

    def work(first):
        """One reader. Each free AI provider gets its own, so several postings are read at the same moment."""
        ai.start_with(first, patient=True)
        try:
            while not stop.is_set():
                with lock:
                    if not todo:
                        return
                    row = todo.pop(0)
                why = _score_one(row, cfg, ptext, stats, backlog_strong, lock)
                if why:
                    with lock:
                        stats["stopped"] = stats["stopped"] or why
                    stop.set()
        except Exception:                        # noqa: BLE001
            log.exception("a reader stopped")
        finally:
            ai.start_with(None)

    firsts = ai.readers()[:len(rows)]
    if len(firsts) == 1:
        work(firsts[0])
    else:
        def side(first):
            try:
                work(first)
            finally:
                store.close()                    # this thread's own database connection
        threads = [threading.Thread(target=side, args=(f,), daemon=True, name="reader-%s" % f) for f in firsts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    if backlog_strong:
        notify.send_backlog_strong(backlog_strong)
    note = store.kv_get("ai_note")
    if note:                                     # a provider's key or credits need attention
        notify.alert_once("ai_note:" + note[:40], note, hours=20)
        store.kv_set("ai_note", None)
    return stats


def rescore_after_profile_change(days: int = 14) -> int:
    """After the profile changes, re-read recent jobs whose result depended on skills."""
    cfg = config.settings()
    rows = store.db().execute(
        "SELECT uid, tier, analysis FROM jobs WHERE state='scored' AND decided_by='ai' AND "
        "tier IN ('rejected','try','unclear') AND scored_at>?", (store.now() - days * 86400,)).fetchall()
    n = 0
    for r in rows:
        try:
            d = (json.loads(r["analysis"] or "{}").get("decision") or {})
        except ValueError:
            d = {}
        years = d.get("min_years")
        if r["tier"] == "rejected" and (not d.get("n_must") or str(d.get("reason", "")).startswith("location")
                                        or (years is not None and years > cfg["max_years"])):
            continue                              # rejected for years or location: skills cannot change that
        store.update_job(r["uid"], state="pending", skip_reason="rescore:" + r["tier"], priority=3)
        n += 1
    return n


def pending_count() -> int:
    return store.db().execute("SELECT COUNT(*) AS n FROM jobs WHERE state='pending'").fetchone()["n"]


# ---------------------------------------------------------------- one full scan

def run_scan(use_ai: bool = True) -> dict:
    cfg = config.settings()
    started = time.time()
    out = {}
    try:
        import_company_list()
    except Exception as e:                       # noqa: BLE001
        log.warning("company list refresh failed: %s", e)
    out["companies"] = scan_companies(cfg)
    if not out["companies"].get("offline"):
        if cfg["himalayas_enabled"]:
            out["himalayas"] = scan_himalayas(cfg)
        out["directory"] = scan_directory(cfg)
        if use_ai:
            out["scoring"] = score_pending(cfg)
        notify.health_alerts(cfg)
        store.kv_set("last_scan", {"at": store.now(), "seconds": int(time.time() - started), "stats": out})
    log.info("scan done in %ds: %s", time.time() - started, json.dumps(out, ensure_ascii=False))
    return out
