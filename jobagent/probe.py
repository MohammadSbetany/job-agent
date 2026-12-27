"""One-off survey of the companies that are not connected yet.

Run on the computer that has normal internet access:

    python3 -m jobagent probe

For every company without a reader it fetches the careers page once (plus robots.txt and, where the
hiring system is recognisable, one sample of its job feed) and writes what it found to
state/probe/. Nothing is sent anywhere; the results are only files in this folder.
"""
from __future__ import annotations

import json
import re
import time
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urljoin, urlparse

from . import config, net, store
from .text import html_to_text, norm

OUT = config.STATE / "probe"
SAMPLES = OUT / "samples"
MAX_SAVE = 400_000

FINGERPRINTS = [
    ("greenhouse", r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_.-]+)"),
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_.-]+)"),
    ("lever", r"(?:jobs|api)\.(?:eu\.)?lever\.co/(?:v0/postings/)?([A-Za-z0-9_.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)"),
    ("ashby", r"api\.ashbyhq\.com/posting-api/job-board/([^\"'?/\s<]+)"),
    ("comeet", r"comeet\.com?/jobs/([^/\"'\s<]+)/([0-9A-Fa-f]{1,8}\.[0-9A-Fa-f]{1,8})"),
    ("comeet_api", r"careers-api/2\.0/company/([0-9A-Fa-f.]+)/positions\?token=([0-9A-Za-z]+)"),
    ("comeet_widget", r"[\"']?company-uid[\"']?\s*[:=]\s*[\"']([0-9A-Fa-f.]+)[\"']"),
    ("comeet_widget_token", r"[\"']?token[\"']?\s*[:=]\s*[\"']([0-9A-F]{20,40})[\"']"),
    ("comeet_any", r"comeet"),
    ("workday", r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:wday/cxs/[^/]+/)?(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"),
    ("bamboohr", r"([a-z0-9-]+)\.bamboohr\.com"),
    ("workable", r"apply\.workable\.com/(?:api/v\d/(?:widget/)?accounts/)?([A-Za-z0-9_-]+)"),
    ("recruitee", r"([a-z0-9-]+)\.recruitee\.com"),
    ("smartrecruiters", r"(?:jobs|careers|api)\.smartrecruiters\.com/(?:v1/companies/)?([A-Za-z0-9_-]+)"),
    ("rippling", r"ats\.rippling\.com/([A-Za-z0-9_-]+)"),
    ("breezy", r"([a-z0-9-]+)\.breezy\.hr"),
    ("teamtailor", r"([a-z0-9-]+)\.teamtailor\.com|teamtailor-cdn"),
    ("jobvite", r"jobs\.jobvite\.com/([A-Za-z0-9_-]+)"),
    ("icims", r"([a-z0-9-]+)\.icims\.com"),
    ("eightfold", r"eightfold\.ai|/api/pcsx/|/api/apply/v2/jobs"),
    ("hibob", r"([a-z0-9-]+)\.careers\.hibob\.com"),
    ("personio", r"([a-z0-9-]+)\.jobs\.personio\.(?:de|com)"),
    ("pinpoint", r"([a-z0-9-]+)\.pinpointhq\.com"),
    ("jazzhr", r"([a-z0-9-]+)\.applytojob\.com"),
    ("freshteam", r"([a-z0-9-]+)\.freshteam\.com"),
    ("zoho", r"zohorecruit|zoho\.com/recruit"),
    ("phenom", r"phenompeople|phenom\.com|cdn\.phenom"),
    ("successfactors", r"successfactors|jobs2web"),
    ("oracle", r"oraclecloud\.com/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_-]+)"),
    ("dueto", r"dueto\.io/([A-Za-z0-9_-]+)"),
    ("gh_param", r"gh_jid="),
    ("civi", r"civi\.co\.il|app\.civi"),
    ("adam", r"adamtotal\.co\.il|niloosoft|hunterhrms"),
    ("notion", r"notion\.site|notion\.so/"),
    ("linkedin_jobs", r"linkedin\.com/company/[^\"'\s<]+/jobs"),
    ("wp_json", r"/wp-json/"),
    ("next_data", r"__NEXT_DATA__"),
    ("nuxt", r"__NUXT__"),
    ("jsonld_jobposting", r"\"@type\"\s*:\s*\"JobPosting\""),
    ("webflow", r"webflow"),
    ("wix", r"wixstatic|wix\.com"),
    ("framer", r"framerusercontent|framer\.com"),
    ("cloudflare_challenge", r"cf-chl|challenge-platform|Just a moment"),
]
JOBISH = re.compile(r"job|career|position|opening|vacanc|role|apply|משר|קריירה|דרושים|وظائف|وظيفة", re.I)
TITLEISH = re.compile(r"engineer|developer|manager|analyst|designer|specialist|lead|scientist|architect|"
                      r"intern|student|מפתח|מהנדס|מנהל|בודק|ראש|סטודנט", re.I)


def _slug(name: str, i: int) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", norm(name).encode("ascii", "ignore").decode() or "company").strip("-")
    return "%03d-%s" % (i, s[:40] or "company")


def _save(slug: str, suffix: str, body: bytes) -> str:
    path = SAMPLES / ("%s.%s" % (slug, suffix))
    path.write_bytes(body[:MAX_SAVE])
    return path.name


def _get(url, data=None, headers=None, method=None):
    """(status, body bytes, error text). Never raises."""
    try:
        status, body = net.fetch(url, data=data, headers=headers, timeout=20, method=method, retries=1)
        return status, body, ""
    except Exception as e:                       # noqa: BLE001
        return 0, b"", str(e)[:200]


def robots_allows(url: str, cache: dict) -> tuple:
    """(allowed, note) for our user agent, from the site's robots.txt."""
    u = urlparse(url)
    root = "%s://%s" % (u.scheme, u.netloc)
    if root not in cache:
        status, body, err = _get(root + "/robots.txt")
        rp = urllib.robotparser.RobotFileParser()
        if status == 200 and b"<html" not in body[:300].lower():
            rp.parse(body.decode("utf-8", "replace").splitlines())
            cache[root] = (rp, "robots.txt read")
        elif status in (401, 403):
            cache[root] = (None, "robots.txt answered %s" % status)
        else:
            cache[root] = (False, "no robots.txt (%s)" % (status or err))
    rp, note = cache[root]
    if rp is False:
        return True, note
    if rp is None:
        return False, note
    return rp.can_fetch("jobagent", url), note


def fingerprints(text: str) -> dict:
    found = {}
    for name, pattern in FINGERPRINTS:
        hits = []
        for m in re.finditer(pattern, text, re.I):
            g = [x for x in m.groups() if x] or [m.group(0)[:60]]
            if g not in hits:
                hits.append(g)
            if len(hits) >= 4:
                break
        if hits:
            found.setdefault(name, []).extend(hits)
    return found


def html_facts(html: str, base: str) -> dict:
    anchors = re.findall(r"<a\b[^>]*href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.I | re.S)
    jobish, seen = [], set()
    for href, inner in anchors:
        label = html_to_text(inner)[:90]
        full = urljoin(base, href)
        if full in seen:
            continue
        if TITLEISH.search(label) or (JOBISH.search(href) and len(label) > 8):
            seen.add(full)
            jobish.append([label, full])
    text = html_to_text(re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", html, flags=re.I | re.S))
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return {
        "title": html_to_text(title.group(1))[:120] if title else "",
        "html_bytes": len(html), "text_chars": len(text), "anchors": len(anchors),
        "jobish_links": jobish[:60], "jobish_count": len(jobish),
        "iframes": re.findall(r"<iframe\b[^>]*src=[\"']([^\"']+)", html, re.I)[:8],
        "scripts": len(re.findall(r"<script\b", html, re.I)),
        "text_head": text[:600],
    }


def platform_samples(slug: str, url: str, fp: dict) -> dict:
    """Where the hiring system is recognisable, fetch one list sample and one job sample."""
    out = {}
    u = urlparse(url)
    host = u.hostname or ""

    def grab(key, target, data=None, headers=None, method=None):
        status, body, err = _get(target, data=data, headers=headers, method=method)
        out[key] = {"url": net.redact(target), "status": status, "bytes": len(body), "error": err,
                    "file": _save(slug, key + ".txt", body) if body else ""}
        try:
            return json.loads(body.decode("utf-8", "replace")) if status == 200 else None
        except ValueError:
            return None

    m = re.search(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:wday/cxs/[^/]+/)?(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", url)
    if m:
        tenant, wd, site = m.group(1), m.group(2), m.group(3)
        base = "https://%s.%s.myworkdayjobs.com/wday/cxs/%s/%s" % (tenant, wd, tenant, site)
        payload = json.dumps({"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "Israel"}).encode()
        data = grab("workday_list", base + "/jobs", data=payload, headers={"Content-Type": "application/json"}, method="POST")
        posts = (data or {}).get("jobPostings") or []
        if posts and posts[0].get("externalPath"):
            grab("workday_job", base + posts[0]["externalPath"])
        out["platform"] = {"name": "workday", "tenant": tenant, "wd": wd, "site": site}
    if "/api/pcsx/" in url or (parse_qs(u.query).get("domain") and "careers" in u.path):
        domain = (parse_qs(u.query).get("domain") or [host.split(".", 1)[-1]])[0]
        base = "https://%s" % host
        data = grab("eightfold_pcsx", "%s/api/pcsx/search?domain=%s&query=&location=Israel&start=0" % (base, domain))
        data2 = grab("eightfold_v2", "%s/api/apply/v2/jobs?domain=%s&location=Israel&start=0&num=10" % (base, domain))
        pid = None
        try:
            pid = ((data or {}).get("data") or {}).get("positions", [{}])[0].get("id")
        except (AttributeError, IndexError):
            pass
        if not pid:
            try:
                pid = (data2 or {}).get("positions", [{}])[0].get("id")
            except (AttributeError, IndexError):
                pass
        if pid:
            grab("eightfold_job", "%s/api/pcsx/position_details?position_id=%s&domain=%s&hl=en" % (base, pid, domain))
            grab("eightfold_job_v2", "%s/api/apply/v2/jobs/%s?domain=%s" % (base, pid, domain))
        out["platform"] = {"name": "eightfold", "host": host, "domain": domain}
    if host.endswith(".bamboohr.com"):
        data = grab("bamboohr_list", "https://%s/careers/list" % host)
        rows = (data or {}).get("result") or []
        if rows:
            grab("bamboohr_job", "https://%s/careers/%s/detail" % (host, rows[0].get("id")))
        out["platform"] = {"name": "bamboohr", "tenant": host.split(".")[0]}
    if host.endswith(".recruitee.com"):
        grab("recruitee_list", "https://%s/api/offers/" % host)
        out["platform"] = {"name": "recruitee", "tenant": host.split(".")[0]}
    m = re.search(r"apply\.workable\.com/([A-Za-z0-9_-]+)", url)
    if m:
        grab("workable_widget", "https://apply.workable.com/api/v1/widget/accounts/%s?details=true" % m.group(1))
        out["platform"] = {"name": "workable", "account": m.group(1)}
    m = re.search(r"ats\.rippling\.com/([A-Za-z0-9_-]+)", url)
    if m:
        data = grab("rippling_list", "https://api.rippling.com/platform/api/ats/v1/board/%s/jobs" % m.group(1))
        if isinstance(data, list) and data:
            jid = data[0].get("uuid") or data[0].get("id")
            grab("rippling_job", "https://api.rippling.com/platform/api/ats/v1/board/%s/jobs/%s" % (m.group(1), jid))
        out["platform"] = {"name": "rippling", "board": m.group(1)}
    if host == "www.amazon.jobs":
        grab("amazon_list", "https://www.amazon.jobs/en/search.json?country=ISR&result_limit=10&offset=0")
        out["platform"] = {"name": "amazon"}
    m = re.search(r"https://([a-z0-9.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_-]+)", url)
    if m:
        loc = (parse_qs(u.query).get("locationId") or [""])[0]
        finder = "findReqs;siteNumber=%s,facetsList=LOCATIONS%%3BTITLES,limit=10%s,sortBy=POSTING_DATES_DESC" % (
            m.group(2), (",locationId=%s" % loc) if loc else "")
        data = grab("oracle_list", "https://%s/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                                   "&expand=requisitionList.secondaryLocations&finder=%s" % (m.group(1), finder))
        try:
            rid = data["items"][0]["requisitionList"][0]["Id"]
            grab("oracle_job", "https://%s/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all"
                               "&onlyData=true&finder=ById;Id=%%22%s%%22,siteNumber=%s" % (m.group(1), rid, m.group(2)))
        except (TypeError, KeyError, IndexError):
            pass
        out["platform"] = {"name": "oracle", "host": m.group(1), "site": m.group(2), "locationId": loc}
    for name, hits in fp.items():
        if name == "smartrecruiters" and "sr_list" not in out:
            grab("sr_list", "https://api.smartrecruiters.com/v1/companies/%s/postings?limit=10" % hits[0][0])
        if name == "hibob" and "hibob_list" not in out:
            grab("hibob_list", "https://%s.careers.hibob.com/api/job-ad" % hits[0][0])
        if name == "teamtailor" and hits[0][0] and "." not in hits[0][0] and "tt_feed" not in out:
            grab("tt_feed", "https://%s.teamtailor.com/jobs.rss" % hits[0][0])
        if name == "breezy" and "breezy_list" not in out:
            grab("breezy_list", "https://%s.breezy.hr/json" % hits[0][0])
        if name == "personio" and "personio_feed" not in out:
            grab("personio_feed", "https://%s.jobs.personio.de/xml" % hits[0][0])
    return out


def probe_one(args) -> dict:
    i, c, robots = args
    name, source, careers = c["name"], c.get("sourceUrl") or "", c.get("careersUrl") or ""
    slug = _slug(name, i)
    r = {"i": i, "name": name, "slug": slug, "sourceUrl": net.redact(source), "careersUrl": careers,
         "openPositions": c.get("openPositions"), "category": c.get("category"), "locations": c.get("locations"),
         "confidence": c.get("confidence"), "notes": c.get("notes")}
    url = source or careers
    try:
        allowed, note = robots_allows(url, robots)
        r["robots"] = {"allowed": allowed, "note": note}
        status, body, err = _get(url)
        text = body.decode("utf-8", "replace")
        r["fetch"] = {"status": status, "bytes": len(body), "error": err}
        is_json = text.lstrip()[:1] in ("{", "[")
        r["kind"] = "json" if is_json else ("html" if "<" in text[:2000] else "other")
        if body:
            r["file"] = _save(slug, "main.txt", body)
        fp = fingerprints(text)
        if is_json:
            try:
                data = json.loads(text)
                r["json_shape"] = _shape(data)
            except ValueError:
                r["json_shape"] = "unparseable"
        elif r["kind"] == "html":
            r["html"] = html_facts(text, url)
        # the human careers page (often different from the technical source link)
        if careers and status != 0:
            s2, b2, e2 = _get(careers)
            t2 = b2.decode("utf-8", "replace")
            r["careers_fetch"] = {"status": s2, "bytes": len(b2), "error": e2}
            if b2 and t2[:3000] != text[:3000]:
                r["careers_file"] = _save(slug, "careers.txt", b2)
                for k, v in fingerprints(t2).items():
                    fp.setdefault(k, []).extend(x for x in v if x not in fp.get(k, []))
                if "<" in t2[:2000] and "html" not in r:
                    r["html"] = html_facts(t2, careers)
        r["fingerprints"] = fp
        r["platform_samples"] = platform_samples(slug, url, fp)
    except Exception as e:                       # noqa: BLE001
        r["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    return r


def _shape(data, depth: int = 0):
    """Short description of a JSON document's structure."""
    if depth > 3:
        return "…"
    if isinstance(data, dict):
        return {k: _shape(v, depth + 1) for k, v in list(data.items())[:25]}
    if isinstance(data, list):
        return ["%d items" % len(data), _shape(data[0], depth + 1)] if data else []
    if isinstance(data, str):
        return "str(%d)" % len(data)
    return type(data).__name__


def run() -> None:
    config.ensure_dirs()
    SAMPLES.mkdir(parents=True, exist_ok=True)
    print("Reading the company list…")
    listing = net.get_json(config.settings()["company_list_url"], timeout=60)
    by_name = {c.get("name"): c for c in listing.get("companies", [])}
    rows = store.companies("status IN ('unsupported','failing') OR (ats != '' AND status = 'new' AND fails > 0)")
    todo = []
    for row in rows:
        c = dict(by_name.get(row["name"]) or {"name": row["name"], "sourceUrl": row["url"], "careersUrl": row["url"]})
        c["db_status"], c["db_error"] = row["status"], row["last_error"]
        todo.append(c)
    print("Checking %d companies that are not connected yet (about 2 minutes)…" % len(todo))
    robots = {}
    started = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for n, r in enumerate(pool.map(probe_one, [(i, c, robots) for i, c in enumerate(todo, 1)]), 1):
            results.append(r)
            f = r.get("fetch") or {}
            print("  %3d/%d  %-34s %s" % (n, len(todo), r["name"][:34], f.get("status") or r.get("error") or f.get("error")))
    (OUT / "results.json").write_text(json.dumps({"at": int(time.time()), "results": results}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    print("\nDone in %d seconds. Results saved in %s" % (time.time() - started, OUT))
    print("Tell Claude it is finished. Nothing was sent anywhere.")
