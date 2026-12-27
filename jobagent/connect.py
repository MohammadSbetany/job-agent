"""Try every available way to connect the companies that are not read yet.

    python3 -m jobagent connect            # all companies that are not connected
    python3 -m jobagent connect "Intel"    # only names containing this text

For each company it tries, in order: a known setup, the hiring system named in its link, a hiring
system embedded in its careers page, and finally reading the careers page itself. Each way is tested
live; the first that returns jobs is kept. What could not be connected gets a reason, shown by
/not_included in the bot. A report is written to state/connect-report.json.
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import ai, config, net, pages, sources, store
from .probe import fingerprints
from .text import classify_location, norm

REPORT = config.STATE / "connect-report.json"

_IL_FEED = {"country": "IL"}


def _wd(tenant, wd, site):
    return {"link": "https://%s.%s.myworkdayjobs.com/%s" % (tenant, wd, site)}


def _ef(host, domain):
    return {"ats": "eightfold", "board": host, "extra": {"host": host, "domain": domain},
            "url": "https://%s/careers?domain=%s&location=Israel" % (host, domain)}


def _page(url, **more):
    from urllib.parse import urlparse as up
    return {"ats": "page", "board": (up(url).hostname or "") + up(url).path.rstrip("/"), "url": url, "extra": dict(more, url=url)}


def _phenom(base):
    return {"ats": "phenom", "board": base.split("//")[1], "extra": {"base": base}, "url": base + "/search-results?keywords=Israel"}


# Known ways to read a company, tried in this order before the general ones. Names are matched in lower case.
OVERRIDES = [
    ("amazon", [{"ats": "amazon", "board": "israel", "extra": {}, "url": "https://www.amazon.jobs/en/search?country=ISR"}]),
    ("datadog", [{"link": "https://boards-api.greenhouse.io/v1/boards/datadog/jobs"}]),
    ("sensi", [{"link": "https://jobs.ashbyhq.com/sensi-ai"}]),
    ("overwolf", [{"link": "https://www.comeet.com/jobs/overwolf/B1.001"}]),
    ("abbott", [_wd("abbott", "wd5", "abbottcareers")]),
    ("ge vernova", [_wd("gevernova", "wd5", "Vernova_ExternalSite")]),
    ("thales", [_wd("thales", "wd3", "Careers")]),
    ("akamai", [{"ats": "oracle", "board": "jobs.akamai.com/CX_1", "url": "https://jobs.akamai.com/en/sites/CX_1/jobs?location=Israel",
                 "extra": {"host": "fa-extu-saasfaprod1.fa.ocs.oraclecloud.com", "site": "CX_1",
                           "locationId": "300000000469279", "public": "https://jobs.akamai.com/en/sites/CX_1"}}]),
    ("elbit", [{"ats": "jsonfeed", "board": "elbitsystemscareer.com", "url": "https://elbitsystemscareer.com/",
                "extra": dict(_IL_FEED, url="https://elbitsystemscareer.com/cron/jobs.json", id="jobId", title="jobTitle", code="jobCode",
                              desc=[("", "description"), ("Requirements", "requirements"), ("Skills", "skills")],
                              loc=["area"], date="openDate", dept="employerName", home="https://elbitsystemscareer.com/")}]),
    ("israel aerospace", [{"ats": "jsonfeed", "board": "jobs.iai.co.il", "url": "https://jobs.iai.co.il/",
                           "extra": dict(_IL_FEED, url="https://jobs.iai.co.il/wp-content/themes/tyco-wp/assets/json/jobs.json", id="id",
                                         title="tl", code="cd", desc=[("", "dc")], loc=["ct"], dept="jc", home="https://jobs.iai.co.il/")}]),
    ("ness technologies", [{"ats": "jsonfeed", "board": "ness-tech.co.il", "url": "https://www.ness-tech.co.il/careers/",
                            "extra": dict(_IL_FEED, url="https://www.ness-tech.co.il/careers/api/Careers/GetAllItems", list="allOrderDetailsList",
                                          id="index", title="title", code="index", desc=[("", "posDescription")], loc=["posLocation"],
                                          date="lastUpdated", date_kind="updated", dept="profName", home="https://www.ness-tech.co.il/careers/")}]),
    ("priority software", [{"ats": "jsonfeed", "board": "priority-software.com", "url": "https://www.priority-software.com/il/careers/",
                            "extra": {"url": "https://www.priority-software.com/il/wp-json/wp/v2/careers?per_page=100", "id": "id",
                                      "title": "title.rendered", "desc": [("", "content.rendered")], "link": "link", "date": "date"}}]),
    ("base44", [_page("https://base44.com/careers")]),
    ("apple", [_page("https://jobs.apple.com/en-us/search?location=israel-ISR", link_pattern=r"/en-us/details/\d", pages=10, country="IL")]),
    # second round: routes found after the first attempt failed
    ("nvidia", [_ef("jobs.nvidia.com", "nvidia.com"), _wd("nvidia", "wd5", "NVIDIAExternalCareerSite")]),
    ("microsoft", [_ef("apply.careers.microsoft.com", "microsoft.com")]),
    ("applied materials", [_ef("careers.appliedmaterials.com", "appliedmaterials.com"), _wd("amat", "wd1", "External")]),
    ("autodesk", [_ef("jobs.autodesk.com", "autodesk.com"), _wd("autodesk", "wd1", "Ext")]),
    ("hp indigo", [_ef("apply.hp.com", "hp.com"), _wd("hp", "wd5", "ExternalCareerSite")]),
    ("salesforce", [_wd("salesforce", "wd12", "External_Career_Site")]),
    ("google", [{"ats": "xmlfeed", "board": "google.com/careers", "url": "https://www.google.com/about/careers/applications/jobs/results?location=Israel",
                 "extra": {"url": "https://www.google.com/about/careers/applications/jobs/feed.xml", "country": "IL",
                           "home": "https://www.google.com/about/careers/applications/jobs/results?location=Israel"}},
                _page("https://www.google.com/about/careers/applications/jobs/results?location=Israel", country="IL")]),
    ("cisco", [_wd("cisco", "wd5", "Cisco_Careers"), _phenom("https://careers.cisco.com/global/en")]),
    ("ge healthcare", [_wd("gehc", "wd5", "GEHC_ExternalSite"), _phenom("https://careers.gehealthcare.com/global/en")]),
    ("palo alto networks", [_wd("paloaltonetworks", "wd5", "panwexternalcareers"),
                            _page("https://jobs.paloaltonetworks.com/en/location/israel-jobs/47263/294640/2", country="IL")]),
    ("unity", [{"link": "https://job-boards.greenhouse.io/unity3d"},
               {"ats": "embedded", "board": "unity.com/careers", "url": "https://unity.com/careers/positions?location=isr-tel-aviv",
                "extra": {"url": "https://unity.com/careers/positions", "country": "IL",
                          "rx": r'\{"title":"(?P<title>[^"]+)","locations":\[(?P<loc>[^\]]*)\][^{}]*?"department":"(?P<dept>[^"]*)"'
                                r'[^{}]*?"id":"(?P<id>[^"]+)"[^{}]*?"externalUrl":"(?P<url>https://[^"]+)"'}}]),
    ("atera", [{"link": "https://www.comeet.com/jobs/atera/63.00B"}]),
    ("hyro", [{"link": "https://www.comeet.com/jobs/hyro/B9.00A"}]),
    ("imagen ai", [{"link": "https://www.comeet.com/jobs/imagen-ai/78.00F"}]),
    ("komodor", [{"link": "https://www.comeet.com/jobs/komodor/96.005"}]),
    ("seatpick", [{"link": "https://www.comeet.com/jobs/seatpick/8B.005"}]),
    ("camtek", [{"link": "https://www.comeet.com/jobs/camtek/F4.00D"}, _page("https://www.camtek.com/careers/open-positions/")]),
    ("ionix", [{"link": "https://www.comeet.com/jobs/ionix/08.003"}]),
    ("servicenow", [{"link": "https://jobs.smartrecruiters.com/ServiceNow"}]),
    ("meltwater", [_page("https://jobs.jobvite.com/meltwater/jobs")]),
    ("nol8", [_page("https://nol8.io/careers/")]),
    # the Civil Service recruitment site: its public data service (all ministries' open tenders, with requirements)
    ("israeli government ministries", [{
        "ats": "jsonfeed", "board": "merkava.mrp.gov.il", "url": "https://merkava.mrp.gov.il/giusp/index.html#/",
        "extra": dict(_IL_FEED, url="https://merkava.mrp.gov.il/sap/opu/odata/ILG/GIUS_PUBLIC_AREA_SRV/SearchDataIdSet?$format=json&sap-client=470",
                      page_size=50, page_tpl="&$top={size}&$skip={skip}", hours=6, list="d.results", id="TenderNumber", title="TenderName",
                      code="TenderNumber", desc=[("Role", "JobName"), ("", "JobDes"), ("Requirements", "JobRequirements")],
                      loc=["LocationName"], date="TenderPublicationDate", dept="OfficeName", strict=True,
                      home="https://merkava.mrp.gov.il/giusp/index.html#/")}]),
    ("scd", [_page("https://www.scd-infrared.com/find-a-job/", pages=4, page_tpl="https://www.scd-infrared.com/find-a-job/page/{n}/")]),
]
EXTRA_COMPANIES = [   # useful additions found while surveying
    ("Wix", "https://jobs.smartrecruiters.com/Wix2"),
]
# Job boards that are not on the company list: added by themselves when the agent starts.
SITES = [
    ("HUJI Career (Hebrew University)", {
        "ats": "jsonfeed", "board": "hujicareer.co.il", "url": "https://hujicareer.co.il/jobs/",
        "extra": dict(_IL_FEED, url="https://hujicareer.co.il/wp-json/wp/v2/jobs?orderby=date&order=desc&_fields=id,date,link,title,content",
                      page_size=100, page_tpl="&per_page={size}&offset={skip}", max_pages=5, hours=3, id="id", title="title.rendered",
                      desc=[("", "content.rendered")], link="link", date="date", strict=True, home="https://hujicareer.co.il/jobs/")}),
]
PATIENT = True                               # the command waits for a busy AI; the background agent comes back later instead


def ensure_sites() -> None:
    """Add the built-in job boards, and refresh the settings of feeds whose reading rules changed."""
    con = store.db()
    for name, det in SITES:
        key = store.company_key(det["ats"], det["board"], "")
        if not con.execute("SELECT 1 FROM companies WHERE key=?", (key,)).fetchone():
            con.execute("INSERT INTO companies(key,name,url,ats,board,region,extra,origin,status,added_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (key, name, det["url"], det["ats"], det["board"], "", json.dumps(det["extra"], ensure_ascii=False), "site", "new", store.now()))
    for row in store.companies("ats='jsonfeed' AND status IN ('new','ok','failing')"):
        ov = [c for c in _override(row["name"]) if c.get("ats") == "jsonfeed" and c.get("board") == row["board"]]
        if ov and json.loads(row["extra"] or "{}") != json.loads(json.dumps(ov[0]["extra"])):
            con.execute("UPDATE companies SET extra=? WHERE key=?", (json.dumps(ov[0]["extra"], ensure_ascii=False), row["key"]))
    # job boards carry every profession: jobs stored before that rule existed are filtered by title now
    from .text import strong_tech_title
    for row in store.companies("ats IN ('jsonfeed','startupjobs') AND status IN ('new','ok','failing')"):
        if row["ats"] != "startupjobs" and not json.loads(row["extra"] or "{}").get("strict"):
            continue
        for j in con.execute("SELECT uid, title FROM jobs WHERE company_key=? AND state='pending'", (row["key"],)).fetchall():
            if not strong_tech_title(j["title"] or ""):
                con.execute("UPDATE jobs SET state='skipped', skip_reason='not software', description='' WHERE uid=?", (j["uid"],))


# Every way was tried and failed: these, and only these, are shown by /not_included.
FINAL = [
    ("cura9", "no careers page yet (its site says “coming soon”); its jobs appear only on LinkedIn, which forbids automated reading"),
    ("mobile group", "its careers link leads only to LinkedIn, which forbids automated reading"),
    ("gzillionstars", "no job list exists: applications go through a Google Form"),
    ("resident", "the company closed its job board and has no other careers page"),
    ("meta", "its site prohibits automated collection without written permission"),
    ("check point", "its careers site refuses automated readers, and it has no other job feed"),
    ("rafael", "its careers site answers automated readers with a browser check, and it has no other job feed"),
    ("decart", "no careers page on its website"),
    ("qbiq", "no careers page on its website"),
    ("traffico", "no careers page on its website"),
    ("treat security", "no careers page on its website"),
    ("revuze", "its careers page lists no roles (applications by email)"),
    ("finq", "its job board requires signing in"),
    ("employment service", 'its gov.il page hands job data only to a browser session; government tenders are read from the Civil Service site instead'),
    ("ministry of education", 'its gov.il page hands job data only to a browser session; government tenders are read from the Civil Service site instead'),
    ("enforcement and collection authority", 'its gov.il page hands job data only to a browser session; government tenders are read from the Civil Service site instead'),
]
# Connected in the first round but worth another look (wrong page, or only part of the list was found).
REDO = ("palo alto networks", "nogamy", "israel railways",
        "national insurance institute", "deloitte", "nol8", "scd", "decart", "qbiq", "traffico", "treat security", "revuze")


def _named(table, name: str):
    n = norm(name)
    for key, value in table:
        if n == key or n.startswith(key + " "):
            return value
    return None


def _override(name: str):
    return _named(OVERRIDES, name) or []


def _from_link(link: str):
    det = sources.detect(link) or sources.detect_more(link)
    if det:
        det = dict(det)
        det["url"] = sources.public_url(det["ats"], det["board"], det["region"], det["extra"]) or link
    return det


def _from_page(html: str, source: str = ""):
    """A hiring system embedded in the company's own page."""
    fp = fingerprints(html)
    uid = re.search(r"comeet\.co[m]?/careers-api/2\.0/company/([0-9A-Fa-f]{2}\.[0-9A-Fa-f]{3})", source or "")
    token = next((h[0] for h in fp.get("comeet_widget_token", []) if re.match(r"^[0-9A-F]{24,}$", h[0])), None)
    if uid and token:                            # the company number from its link, the public token from its page
        return {"ats": "comeet", "board": uid.group(1).upper(), "region": "", "extra": {"uid": uid.group(1), "token": token}, "url": ""}
    for name in ("greenhouse", "lever", "ashby"):
        for hit in fp.get(name, []):
            slug = hit[0]
            if slug.lower() in ("embed", "js", "css", "v1", "boards", "postings", "job-board", "maintainx"):
                continue
            base = {"greenhouse": "https://job-boards.greenhouse.io/%s", "lever": "https://jobs.lever.co/%s",
                    "ashby": "https://jobs.ashbyhq.com/%s"}[name]
            det = _from_link(base % slug)
            if det:
                return det
    for hit in fp.get("comeet", []):
        if len(hit) >= 2:
            return _from_link("https://www.comeet.com/jobs/%s/%s" % (hit[0], hit[1]))
    if fp.get("comeet_widget") and fp.get("comeet_widget_token"):
        uid, token = fp["comeet_widget"][0][0], fp["comeet_widget_token"][0][0]
        return {"ats": "comeet", "board": uid.upper(), "region": "", "extra": {"uid": uid, "token": token}, "url": ""}
    for hit in fp.get("comeet_api", []):
        return {"ats": "comeet", "board": hit[0].upper(), "region": "", "extra": {"uid": hit[0], "token": hit[1]}, "url": ""}
    for hit in fp.get("workday", []):
        if len(hit) >= 3:
            return _from_link("https://%s.%s.myworkdayjobs.com/%s" % (hit[0], hit[1], hit[2]))
    for name, tpl in (("bamboohr", "https://%s.bamboohr.com/careers"), ("recruitee", "https://%s.recruitee.com/"),
                      ("workable", "https://apply.workable.com/%s"), ("rippling", "https://ats.rippling.com/%s/jobs"),
                      ("smartrecruiters", "https://jobs.smartrecruiters.com/%s")):
        for hit in fp.get(name, []):
            if hit[0].lower() in ("www", "app", "staticfe", "api", "v1", "companies", "static", "assets"):
                continue
            det = _from_link(tpl % hit[0])
            if det:
                return det
    return None


def _refusal(e) -> str:
    if isinstance(e, net.NotAllowed):
        return "the site's robots.txt does not allow automated reading"
    if isinstance(e, net.HttpError):
        if e.security_check:
            return "the site answers automated readers with a browser check (HTTP %s)" % e.status
        return ("the site turned the reader away as too frequent (HTTP 429)" if e.status == 429
                else "the site blocks automated readers (HTTP %s)" % e.status if e.status in (401, 403, 406)
                else "careers page not found (HTTP 404)" if e.status == 404 else "the site answered HTTP %s" % e.status)
    if isinstance(e, ConnectionError):
        return "the site could not be reached"
    if isinstance(e, sources.SourceError):
        return str(e).replace("soft: ", "")[:160]
    return "%s: %s" % (type(e).__name__, net.redact(str(e))[:140])


def _try(det: dict, expected) -> dict:
    """Run one way of reading a company, live. Returns a result dict; never raises."""
    r = {"ats": det["ats"], "board": det["board"], "ok": False, "jobs": 0, "israel": 0, "titles": [], "error": ""}
    try:
        extra = dict(det.get("extra") or {})
        if det["ats"] == "comeet" and not extra.get("token"):
            extra["token"] = sources.comeet_token(extra["slug"], extra.get("uid") or det["board"])
            det["extra"] = extra
        jobs = None
        for attempt in range(3):
            try:
                jobs = sources.fetch_board(det["ats"], det["board"], det.get("region", ""), extra)
                break
            except sources.SourceError as e:
                if str(e).startswith("soft:") and attempt < 2 and PATIENT:
                    time.sleep(40)                # the AI was busy: wait and ask again
                    continue
                raise
        r["jobs"] = len(jobs)
        local = [j for j in jobs if classify_location(j.get("location") or "", j.get("country") or "", j.get("remote"))
                 in ("israel", "remote", "unknown")]
        r["israel"] = len(local)
        r["titles"] = [j["title"][:60] for j in (local or jobs)[:4]]
        if jobs and jobs[0].get("detail"):
            sample = dict((local or jobs)[0])
            try:
                sources.fetch_detail(sample)
                r["detail_chars"] = len(sample.get("description") or "")
            except (net.NotAllowed, net.HttpError) as e:
                r["detail_error"] = _refusal(e)
                r["detail_chars"] = 0
            if r["detail_chars"] < 80:
                r["titles_only"] = True           # the list is readable, the job pages are not
        if not jobs and det["ats"] == "page":
            chars = int(store.kv_get("pagechars:" + det["extra"]["url"], 0) or 0)
            if expected or chars < 1000:
                r["error"] = "could not find the job list on the page" if chars >= 1000 else \
                    "the page is built by JavaScript: a plain reader sees no jobs on it"
                return r
        r["ok"] = True
    except Exception as e:                       # noqa: BLE001
        r["error"] = _refusal(e)
    return r


def _looks_like_page(url: str) -> bool:
    return bool(url) and not re.search(r"/api/|\.json|wp-json|boards-api|/wday/|careers-api|/v1/|\.xml", url)


def connect_one(task: dict) -> dict:
    """Work out how to read one company. Network only: the database is updated by the caller."""
    name, source, careers, expected = task["name"], task.get("source") or "", task.get("careers") or "", task.get("expected")
    out = {"name": name, "key": task["key"], "expected": expected, "tries": [], "chosen": None, "reason": "", "robots": "",
           "was": task.get("was", "")}
    final = _named(FINAL, name)
    if final:
        out.update(reason=final, final=True, human=careers or source)
        try:
            out["human"] = net.resolve_short(careers) if careers else source
        except Exception:                        # noqa: BLE001
            pass
        return out
    candidates = []
    for ov in _override(name):
        candidates.append(_from_link(ov["link"]) if ov.get("link") else dict(ov, region=""))
    det = _from_link(source) if source else None
    if det:
        candidates.append(det)
    human = ""
    html = ""
    try:
        human = net.resolve_short(careers) if careers else source
        if human and net.allowed(human):
            html = net.get_text(human, timeout=30, retries=1)
            emb = _from_page(html, source)
            if emb:
                emb["url"] = emb.get("url") or human
                candidates.append(emb)
    except Exception as e:                       # noqa: BLE001
        out["page_error"] = _refusal(e)
    for url in (human, source):
        if _looks_like_page(url):
            candidates.append({"ats": "page", "board": (urlparse(url).hostname or "") + urlparse(url).path.rstrip("/"),
                               "region": "", "extra": {"url": url}, "url": url})
    seen, fallback = set(), None
    for det in [c for c in candidates if c]:
        ident = (det["ats"], det["board"].lower())
        if ident in seen:
            continue
        seen.add(ident)
        res = _try(det, expected)
        out["tries"].append(res)
        if not res["ok"]:
            continue
        pick = {"ats": det["ats"], "board": det["board"], "region": det.get("region", ""),
                "extra": det.get("extra") or {}, "url": det.get("url") or human or source,
                "jobs": res["jobs"], "titles_only": bool(res.get("titles_only"))}
        if res.get("titles_only") or (det["ats"] == "page" and not res["jobs"]):
            fallback = fallback or pick           # usable, but keep looking for a way that gives full job texts
            continue
        out["chosen"] = pick
        break
    out["chosen"] = out["chosen"] or fallback
    if not out["chosen"]:
        errors = [t["error"] for t in out["tries"] if t["error"]]
        out["reason"] = errors[0] if errors else (out.get("page_error") or "no careers page to read")
        if any("robots" in e for e in errors) and (human or source):
            out["robots"] = net.robots_text(human or source)
    out["human"] = human
    out["page_chars"] = len(pages.page_text(html)) if html else 0
    return out


def run(only: str = "", auto: bool = False):
    """Try the open companies. `auto` is the background agent's own quiet round; it returns what changed."""
    global PATIENT
    say = (lambda *a: None) if auto else print
    config.ensure_dirs()
    PATIENT = not auto
    if not auto:
        ai.EXTRA_BUDGET = 400                    # reading careers pages needs AI calls beyond the daily scoring budget
    listing = {}
    try:
        data = net.get_json(config.settings()["company_list_url"], timeout=60)
        listing = {c.get("name"): c for c in data.get("companies", [])}
    except Exception as e:                       # noqa: BLE001
        say("Could not load the company list (%s); using what is stored." % e)
    from . import scan
    for name, url in EXTRA_COMPANIES:
        scan.add_company(name, url, origin="extra")
    ensure_sites()
    rows = store.companies("status != 'removed'")
    tasks = []
    for row in rows:
        open_ = row["status"] in ("unsupported", "failing") or (row["ats"] and row["last_ok"] is None and row["fails"] > 0)
        again = bool(_named([(k, True) for k in REDO], row["name"]) or _named(FINAL, row["name"]))
        if row["ats"] == "startupjobs" or row["origin"] == "site" or not (open_ or again):
            continue
        if row["final"] and (auto or (not _named(FINAL, row["name"]) and not only)):
            continue                             # settled: every way was tried
        if auto and not open_ and store.kv_get("redo:" + row["key"]):
            continue                             # already looked at again
        if only and only.lower() not in row["name"].lower():
            continue
        c = listing.get(row["name"]) or {}
        tasks.append({"name": row["name"], "key": row["key"], "source": c.get("sourceUrl") or row["url"],
                      "careers": c.get("careersUrl") or row["url"], "expected": c.get("openPositions"),
                      "was": row["ats"] if row["status"] in ("new", "ok") else ""})
    say("Trying %d companies, each in every way known. This takes 5 to 15 minutes." % len(tasks))
    if not auto:
        store.kv_set("ai_pause_until", store.now() + 1500)   # the background agent waits with scoring meanwhile
    results, done = [], 0
    with ThreadPoolExecutor(max_workers=2 if auto else 4) as pool:
        for res in pool.map(connect_one, tasks):
            done += 1
            results.append(res)
            ch = res["chosen"]
            waiting = any("AI not available" in (t.get("error") or "") for t in res["tries"])
            res["ai_wait"] = waiting and not ch
            if auto and not ch and not res.get("final") and not res.get("was"):
                unreachable = "could not be reached" in res["reason"]
                if not waiting and not unreachable:
                    n = int(store.kv_get("autotries:" + res["key"], 0) or 0) + 1
                    store.kv_set("autotries:" + res["key"], n)
                    if n >= 4:                   # failed on four separate days, in every way known
                        res["final"] = True
                        res["reason"] = res["reason"][:150] + " (every known way was tried on four separate days)"
            if auto and res.get("was") and not waiting:
                store.kv_set("redo:" + res["key"], 1)
            say("  %3d/%d  %-30s %s" % (done, len(tasks), res["name"][:30],
                ("OK  %-15s %3d jobs%s" % (ch["ats"], ch.get("jobs", 0), " (titles only)" if ch.get("titles_only") else "")) if ch
                else ("--  not possible: " if res.get("final") else "..  still open: ") + res["reason"][:60]))
            _save(res)
    if not auto:
        store.kv_set("ai_pause_until", 0)
    extra_sites = {}
    if not only and not auto:
        extra_sites["startup_jobs"] = _connect_startupjobs()
        say("  Startup Jobs: %s" % ("OK, %d jobs" % extra_sites["startup_jobs"].get("jobs", 0) if extra_sites["startup_jobs"].get("ok")
                                    else "not yet (%s)" % extra_sites["startup_jobs"].get("error", "")[:70]))
        extra_sites["alljobs"] = _probe_alljobs()
    REPORT.write_text(json.dumps({"at": int(time.time()), "auto": auto, "results": results, "sites": extra_sites},
                                 ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for r in results if r["chosen"])
    never = sum(1 for r in results if r.get("final"))
    say("\nConnected %d of %d. Not possible: %d (listed by /not_included in the bot). Still open: %d."
        % (ok, len(results), never, len(results) - ok - never))
    say("Report: %s" % REPORT)
    return {"connected": [r["name"] for r in results if r["chosen"] and not r.get("was")],
            "improved": [r["name"] for r in results if r["chosen"] and r.get("was")],
            "final": [r["name"] for r in results if r.get("final") and not r["chosen"] and r["key"] not in _was_final],
            "open": [r["name"] for r in results if not r["chosen"] and not r.get("final") and not r.get("was")],
            "ai_wait": any(r.get("ai_wait") for r in results)}


_was_final = set()


def auto_round() -> None:
    """The background agent's own attempt at the companies still open. Tells the user only when something changed."""
    from . import telegram
    _was_final.clear()
    _was_final.update(r["key"] for r in store.companies("final=1"))
    out = run(auto=True)
    nxt = 3 * 3600 if out["ai_wait"] else 24 * 3600 if out["open"] else 14 * 86400
    store.kv_set("autoconnect_next", store.now() + nxt)
    if not (out["connected"] or out["final"]):
        return
    lines = ["🔌 <b>Company connections updated</b>"]
    if out["connected"]:
        lines.append("Now being read: " + ", ".join(out["connected"]))
    if out["final"]:
        lines.append("Not possible, every way was tried: " + ", ".join(out["final"]) + " — see /not_included")
    if out["open"]:
        lines.append("Still trying: " + ", ".join(out["open"]))
    try:
        telegram.send("\n".join(lines).replace("&", "&amp;"), silent=True)
    except Exception:                            # noqa: BLE001
        pass


def _save(res: dict) -> None:
    con = store.db()
    old = res["key"]
    ch = res["chosen"]
    if res.get("final"):
        con.execute("UPDATE companies SET status='unsupported', ats='', final=1, note=?, url=? WHERE key=?",
                    (res["reason"][:200], net.redact(res.get("human") or ""), old))
        return
    if not ch:
        if not res.get("was"):                   # never downgrade a company that is already being read
            con.execute("UPDATE companies SET status='unsupported', final=0, note=? WHERE key=?", (res["reason"][:200], old))
        return
    key = store.company_key(ch["ats"], ch["board"], ch["region"])
    if key == old:
        con.execute("UPDATE companies SET extra=? WHERE key=?", (json.dumps(ch["extra"], ensure_ascii=False), old))
        return
    extra = json.dumps(ch["extra"], ensure_ascii=False)
    url = ch["url"] if ch["url"] and not re.search(r"token=|/api/|\.json|\.xml", ch["url"]) else (res.get("human") or ch["url"])
    try:
        con.execute("UPDATE companies SET key=?, ats=?, board=?, region=?, extra=?, url=?, status='new', fails=0, final=0, "
                    "alerted=0, last_ok=NULL, last_error=NULL, note=NULL WHERE key=?",
                    (key, ch["ats"], ch["board"], ch["region"], extra, net.redact(url or ""), old))
    except Exception:                            # noqa: BLE001 - the same board is already watched under another name
        con.execute("UPDATE companies SET status='removed', note='same job board as another company' WHERE key=?", (old,))


def _connect_startupjobs() -> dict:
    """Startup Jobs offers a public connection for programs: test it and, if it works, add it as a source."""
    out = {"ok": False, "jobs": 0}
    try:
        raw = sources.mcp_call(sources.STARTUP_JOBS, "tools/call", {"name": "search_jobs", "arguments": {"country": "IL", "limit": 3}})
        out["sample"] = json.dumps(raw, ensure_ascii=False)[:6000]
        jobs = sources.startupjobs({})
        out["jobs"] = len(jobs)
        out["titles"] = ["%s | %s | %s | %s" % (j["title"][:50], j.get("company", "")[:30], j["location"][:40], j["url"][:80]) for j in jobs[:6]]
        if jobs:
            one = dict(jobs[0])
            raw = sources.mcp_call(sources.STARTUP_JOBS, "tools/call", {"name": "get_job", "arguments": {"id": one["detail"]["id"]}})
            out["sample_job"] = json.dumps(raw, ensure_ascii=False)[:5000]
            sources.fetch_detail(one)
            out["detail_chars"] = len(one.get("description") or "")
        out["ok"] = bool(jobs) and out.get("detail_chars", 0) >= 80
        if out["ok"]:
            key = store.company_key("startupjobs", "israel-remote", "")
            if not store.db().execute("SELECT 1 FROM companies WHERE key=?", (key,)).fetchone():
                store.db().execute(
                    "INSERT INTO companies(key,name,url,ats,board,region,extra,origin,status,added_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (key, "Startup Jobs", "https://startup.jobs/", "startupjobs", "israel-remote", "", "{}", "site", "new", store.now()))
    except Exception as e:                       # noqa: BLE001
        out["error"] = _refusal(e)
    return out


def _probe_alljobs() -> list:
    """AllJobs showed a browser check on its search pages. Its sitemap of job pages is the last way left."""
    out = [site_probe("https://www.alljobs.co.il/sitemap/sitemap.xml")]
    for name in ("JobsActual_Mobile_0.xml", "JobsActual_PC_0.xml"):
        try:
            address = "https://www.alljobs.co.il/sitemap/" + name
            if not net.allowed(address):
                out.append({"url": name, "robots_allowed": False})
                continue
            status, body = net.fetch(address, timeout=40, retries=0)
            text = body.decode("utf-8", "replace")
            urls = re.findall(r"<loc>([^<]+)</loc>", text)
            out.append({"url": name, "status": status, "bytes": len(body), "urls": len(urls), "first": urls[:3], "head": text[:300]})
            if urls:
                out.append(site_probe(urls[0].replace("&amp;", "&")))
        except Exception as e:                   # noqa: BLE001
            out.append({"url": name, "error": _refusal(e)})
    return out


def site_probe(url: str) -> dict:
    """Can a job site be read at all? (robots.txt, answer code, how much text and how many links)"""
    out = {"url": url}
    try:
        out["robots_allowed"] = net.allowed(url)
        if out["robots_allowed"]:
            status, body = net.fetch(url, timeout=25, retries=0)
            html = body.decode("utf-8", "replace")
            out.update(status=status, bytes=len(body), text_chars=len(pages.page_text(html)),
                       links=[list(x) for x in pages.links_of(html, url)[:60]], head=pages.page_text(html)[:500])
        else:
            out["robots"] = net.robots_text(url)[:3000]
    except Exception as e:                       # noqa: BLE001
        out["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return out
