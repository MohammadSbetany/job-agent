"""Readers for public job feeds. Each returns a list of plain job dicts:

    {ext_id, title, location, country, remote, url, posted_at, date_kind, description, dept}

Only official public feeds are read here. Sites that forbid automated access
(LinkedIn, Indeed, Glassdoor, HireMe) are deliberately not included.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from urllib.parse import parse_qs, quote, urlencode, urlparse

from . import net
from .text import html_to_text

SUPPORTED = ("greenhouse", "lever", "ashby", "comeet")


class SourceError(Exception):
    pass


def _ts(value):
    """ISO string or epoch (s or ms) -> epoch seconds, or None."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return int(value / 1000) if value > 1e11 else int(value)
    try:
        s = str(value).replace("Z", "+00:00")
        s = re.sub(r"\.(\d{1,6})\d*", lambda m: "." + m.group(1).ljust(6, "0"), s)   # Python 3.9 wants 3 or 6 digits
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


# ---------------------------------------------------------------- detection

def detect(url: str):
    """Work out which hiring system a careers link belongs to.

    Returns {"ats", "board", "region", "extra"} or None when it is not one we can read yet.
    """
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    host = u.hostname.lower()
    parts = [p for p in u.path.split("/") if p]
    q = parse_qs(u.query)

    if host.endswith("greenhouse.io"):
        region = ""            # EU and US pages are served by the same API and board name
        board = None
        if host.startswith("boards-api"):
            if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "boards":
                board = parts[2]
        elif parts and parts[0].lower() == "embed":
            board = (q.get("for") or [None])[0]
        elif parts:
            board = parts[0]
        if board and re.match(r"^[A-Za-z0-9_.-]+$", board):
            return {"ats": "greenhouse", "board": board, "region": region, "extra": {}}
        return None

    m = re.match(r"^(?:jobs|api)\.((?:eu\.)?)lever\.co$", host)
    if m:
        region = "eu" if m.group(1) else ""
        if host.startswith("api."):
            board = parts[2] if len(parts) >= 3 and parts[:2] == ["v0", "postings"] else None
        else:
            board = parts[0] if parts else None
        return {"ats": "lever", "board": board, "region": region, "extra": {}} if board else None

    if host in ("jobs.ashbyhq.com", "api.ashbyhq.com"):
        if host.startswith("api."):
            board = parts[2] if len(parts) >= 3 and parts[:2] == ["posting-api", "job-board"] else None
        else:
            board = parts[0] if parts else None
        return {"ats": "ashby", "board": board, "region": "", "extra": {}} if board else None

    if host in ("www.comeet.com", "comeet.com", "www.comeet.co", "comeet.co"):
        uid_re = r"^[0-9A-Fa-f]{1,8}\.[0-9A-Fa-f]{1,8}$"
        if len(parts) >= 4 and parts[0] == "careers-api" and parts[2] == "company":
            uid = parts[3]
            token = (q.get("token") or [""])[0]
            if re.match(uid_re, uid) and token:
                return {"ats": "comeet", "board": uid.upper(), "region": "",
                        "extra": {"uid": uid, "token": token}}
            return None                  # no token and no careers page: cannot be read
        if len(parts) >= 3 and parts[0] == "jobs" and re.match(uid_re, parts[2]):
            return {"ats": "comeet", "board": parts[2].upper(), "region": "",
                    "extra": {"uid": parts[2], "slug": parts[1]}}
        return None
    return None


def public_url(ats: str, board: str, region: str = "", extra=None) -> str:
    extra = extra or {}
    if ats == "greenhouse":
        return "https://job-boards.greenhouse.io/%s" % board
    if ats == "lever":
        return "https://jobs.%slever.co/%s" % ("eu." if region == "eu" else "", board)
    if ats == "ashby":
        return "https://jobs.ashbyhq.com/%s" % board
    if ats == "comeet" and extra.get("slug"):
        return "https://www.comeet.com/jobs/%s/%s" % (extra["slug"], extra.get("uid", board))
    if ats == "workday" and extra.get("tenant"):
        return "https://%s.%s.myworkdayjobs.com/%s" % (extra["tenant"], extra["wd"], extra["site"])
    if ats == "bamboohr":
        return "https://%s.bamboohr.com/careers" % board
    if ats == "recruitee":
        return "https://%s.recruitee.com/" % board
    if ats == "workable":
        return "https://apply.workable.com/%s/" % board
    if ats == "rippling":
        return "https://ats.rippling.com/%s/jobs" % board
    if ats == "smartrecruiters":
        return "https://jobs.smartrecruiters.com/%s" % board
    if ats == "oracle" and extra.get("host"):
        return extra.get("public") or "https://%s/hcmUI/CandidateExperience/en/sites/%s/jobs" % (extra["host"], extra["site"])
    if ats == "amazon":
        return "https://www.amazon.jobs/en/search?country=ISR"
    if ats == "eightfold" and extra.get("host"):
        return "https://%s/careers?domain=%s&location=Israel" % (extra["host"], extra.get("domain", ""))
    if ats == "startupjobs":
        return "https://startup.jobs/"
    if ats == "embedded":
        return extra.get("url", "")
    if ats == "phenom":
        return "%s/search-results?keywords=Israel" % extra.get("base", "")
    if ats == "xmlfeed":
        return extra.get("home", "")
    return ""


# ---------------------------------------------------------------- readers

def greenhouse(board: str, content: bool = True) -> list:
    url = "https://boards-api.greenhouse.io/v1/boards/%s/jobs%s" % (
        quote(board), "?content=true" if content else "")
    data = net.get_json(url, timeout=60)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise SourceError("greenhouse: unexpected answer for %s" % board)
    out = []
    for j in data["jobs"]:
        if not isinstance(j, dict) or not j.get("id") or not j.get("title"):
            continue
        loc = ((j.get("location") or {}).get("name") or "").strip()
        offices = [o.get("name") for o in (j.get("offices") or []) if isinstance(o, dict) and o.get("name")]
        if offices and (not loc or loc.lower() in ("remote", "hybrid")):
            loc = (loc + " " + ", ".join(offices)).strip()
        out.append({
            "ext_id": str(j["id"]),
            "title": j["title"].strip(),
            "location": loc,
            "country": "",
            "remote": None,
            "url": j.get("absolute_url") or "",
            "posted_at": _ts(j.get("first_published") or j.get("updated_at")),
            "date_kind": "posted" if j.get("first_published") else "updated",
            "description": html_to_text(j.get("content")) if content else "",
            "dept": ", ".join(d.get("name", "") for d in (j.get("departments") or []) if isinstance(d, dict)),
        })
    return out


def greenhouse_job(board: str, job_id: str) -> str:
    """Full text of one posting (used for the big directory, where lists are read without bodies)."""
    data = net.get_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (quote(board), quote(job_id)))
    return html_to_text(data.get("content"))


def lever(board: str, region: str = "") -> list:
    url = "https://api.%slever.co/v0/postings/%s?mode=json" % ("eu." if region == "eu" else "", quote(board))
    data = net.get_json(url, timeout=60)
    if not isinstance(data, list):
        raise SourceError("lever: unexpected answer for %s" % board)
    out = []
    for j in data:
        if not isinstance(j, dict) or not j.get("id") or not j.get("text"):
            continue
        cat = j.get("categories") or {}
        locs = [cat.get("location")] + list(cat.get("allLocations") or [])
        seen, places = set(), []
        for p in locs:
            if p and p not in seen:
                seen.add(p)
                places.append(p)
        body = [j.get("descriptionPlain") or html_to_text(j.get("description"))]
        for lst in j.get("lists") or []:
            body.append("%s\n%s" % (lst.get("text", ""), html_to_text(lst.get("content"))))
        body.append(j.get("additionalPlain") or "")
        wt = (j.get("workplaceType") or "").lower()
        out.append({
            "ext_id": str(j["id"]),
            "title": j["text"].strip(),
            "location": "; ".join(places) + (" (Remote)" if wt == "remote" else ""),
            "country": j.get("country") or "",
            "remote": wt == "remote",
            "url": j.get("hostedUrl") or "",
            "posted_at": _ts(j.get("createdAt")),
            "date_kind": "posted",
            "description": "\n".join(b for b in body if b).strip(),
            "dept": " / ".join(x for x in (cat.get("department"), cat.get("team")) if x),
        })
    return out


def ashby(board: str) -> list:
    data = net.get_json("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % quote(board),
                        timeout=60)
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise SourceError("ashby: unexpected answer for %s" % board)
    out = []
    for j in data["jobs"]:
        if not isinstance(j, dict) or not j.get("id") or not j.get("title") or j.get("isListed") is False:
            continue
        places = [j.get("location") or ""]
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        country = addr.get("addressCountry") or ""
        for k in ("addressLocality", "addressCountry"):
            if addr.get(k) and addr[k] not in " ".join(places):
                places.append(addr[k])
        for s in j.get("secondaryLocations") or []:
            if isinstance(s, dict) and s.get("location"):
                places.append(s["location"])
        wt = (j.get("workplaceType") or "").lower()
        remote = (wt == "remote") if wt else bool(j.get("isRemote"))
        out.append({
            "ext_id": str(j["id"]),
            "title": j["title"].strip(),
            "location": ", ".join(p for p in places if p) + (" (Remote)" if remote else ""),
            "country": country if len(places) <= 2 else "",
            "remote": remote,
            "url": j.get("jobUrl") or "",
            "posted_at": _ts(j.get("publishedAt")),
            "date_kind": "posted",
            "description": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
            "dept": " / ".join(x for x in (j.get("department"), j.get("team")) if x),
        })
    return out


def comeet_token(slug: str, uid: str) -> str:
    """The public careers token sits on the company's Comeet careers page."""
    html = net.get_text("https://www.comeet.com/jobs/%s/%s" % (quote(slug), quote(uid)), timeout=40)
    m = re.search(r"^\s*COMPANY_DATA\s*=\s*(\{.*\})\s*;?\s*$", html, re.M)
    if not m:
        raise SourceError("comeet: careers page for %s has no company record" % slug)
    try:
        rec = json.loads(m.group(1))
    except ValueError:
        raise SourceError("comeet: unreadable company record for %s" % slug)
    token = rec.get("token")
    if str(rec.get("company_uid", "")).upper() != uid.upper() or not isinstance(token, str) \
            or not re.match(r"^[0-9A-Za-z]{8,128}$", token):
        raise SourceError("comeet: no usable token for %s" % slug)
    return token


def comeet(uid: str, token: str) -> list:
    url = "https://www.comeet.co/careers-api/2.0/company/%s/positions?%s" % (
        quote(uid), urlencode({"token": token, "details": "true"}))
    data = net.get_json(url, timeout=60)
    if not isinstance(data, list):
        raise SourceError("comeet: unexpected answer for %s" % uid)
    out = []
    for j in data:
        if not isinstance(j, dict) or not j.get("uid") or not j.get("name") or j.get("is_internal"):
            continue
        loc = j.get("location") if isinstance(j.get("location"), dict) else {}
        wt = (j.get("workplace_type") or "").lower()
        details = sorted((d for d in (j.get("details") or []) if isinstance(d, dict) and d.get("value")),
                         key=lambda d: d.get("order") or 0)
        body = "\n".join("%s:\n%s" % (d.get("name", ""), html_to_text(d["value"])) for d in details)
        if j.get("experience_level"):
            body = "Experience level (set by the company): %s\n%s" % (j["experience_level"], body)
        name = (loc.get("name") or "").strip()
        city = (loc.get("city") or "").strip()
        out.append({
            "ext_id": str(j["uid"]),
            "title": j["name"].strip(),
            "location": name if (not city or city.lower() in name.lower()) else "%s, %s" % (name, city),
            "country": loc.get("country") or "",
            "remote": wt == "remote",
            "url": j.get("url_active_page") or j.get("url_comeet_hosted_page") or "",
            "posted_at": _ts(j.get("time_updated")),
            "date_kind": "updated",          # Comeet only gives the last update, not the first posting
            "description": body,
            "dept": j.get("department") or "",
        })
    return out


def himalayas(pages: int = 3, seniority: str = "") -> list:
    """Remote jobs open to people in Israel (official free API, https://himalayas.app/api)."""
    out, seen = [], set()
    for page in range(1, pages + 1):
        params = {"country": "IL", "sort": "recent", "page": page}
        if seniority:
            params["seniority"] = seniority
        data = net.get_json("https://himalayas.app/jobs/api/search?" + urlencode(params), timeout=40)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not jobs:
            break
        for j in jobs:
            guid = j.get("guid") or j.get("applicationLink")
            if not guid or guid in seen or not j.get("title"):
                continue
            seen.add(guid)
            restr = j.get("locationRestrictions") or []
            if not restr:
                where = "Remote (Worldwide)"
            elif len(restr) > 6:
                where = "Remote (%d countries incl. Israel)" % len(restr) if "Israel" in restr \
                    else "Remote (%d countries)" % len(restr)
            else:
                where = "Remote (%s)" % ", ".join(restr)
            sen = ", ".join(j.get("seniority") or [])
            out.append({
                "ext_id": guid,
                "title": j["title"].strip(),
                "company": j.get("companyName") or "",
                "location": where,
                "country": "",
                "remote": True,
                "israel_ok": (not restr) or ("Israel" in restr),
                "url": j.get("applicationLink") or guid,      # their terms: use this link unchanged
                "posted_at": _ts(j.get("pubDate")),
                "date_kind": "posted",
                "description": ("Seniority label on Himalayas: %s\n" % sen if sen else "")
                               + html_to_text(j.get("description")),
                "dept": ", ".join(j.get("categories") or [])[:120],
            })
        time.sleep(0.4)
    return out


def fetch_board(ats: str, board: str, region: str = "", extra=None, content: bool = True) -> list:
    extra = extra or {}
    if ats == "greenhouse":
        return greenhouse(board, content)
    if ats == "lever":
        return lever(board, region)
    if ats == "ashby":
        return ashby(board)
    if ats == "comeet":
        if not extra.get("token"):
            raise SourceError("comeet: no token for %s" % board)
        return comeet(extra.get("uid") or board, extra["token"])
    raise SourceError("unsupported source: %s" % ats)


# ====================================================================== more hiring systems
# Everything below asks the site's robots.txt first (net.polite_*).

import threading  # noqa: E402

from .text import is_israel  # noqa: E402

_SLOW = threading.Lock()          # Workday and Oracle share infrastructure: one request at a time


def _slow_json(url, payload=None):
    for attempt in range(2):
        with _SLOW:
            time.sleep(1.2 if "myworkdayjobs" in url else 0.6)
            try:
                return net.polite_post(url, payload) if payload is not None else net.polite_json(url, timeout=40)
            except net.HttpError as e:
                if e.status != 429 or attempt or e.security_check:
                    raise
                time.sleep(20)                    # asked too fast: wait once, then try again


def _ago(text):
    """'Posted 19 Days Ago' -> epoch seconds (approximate)."""
    t = (text or "").lower()
    now = int(time.time())
    if "today" in t:
        return now
    if "yesterday" in t:
        return now - 86400
    m = re.search(r"(\d+)\+?\s*day", t)
    return now - int(m.group(1)) * 86400 if m else None


def _date(text):
    """Dates as the various systems write them -> epoch seconds, or None."""
    text = (text or "").strip()
    if not text or text == "None":
        return None
    m = re.match(r"^/Date\((\d{12,13})\)/$", text)
    if m:                                         # the way SAP systems write a date
        return int(m.group(1)) // 1000 + 12 * 3600
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}:\d{2}))?", text)
    if m:
        try:
            return int(datetime.strptime(m.group(1) + " " + (m.group(2) or "12:00:00"), "%Y-%m-%d %H:%M:%S").timestamp())
        except ValueError:
            return None
    for f in ("%d/%m/%Y", "%B %d, %Y", "%d.%m.%Y"):
        try:
            return int(datetime.strptime(text, f).timestamp()) + 12 * 3600
        except ValueError:
            continue
    return None


# ---- Workday

def _workday_israel_facets(facets) -> dict:
    """Find the location filter values that mean Israel, whatever this company calls its filters."""
    found = {}

    def walk(items, param):
        for f in items or []:
            p = f.get("facetParameter") or param
            for v in f.get("values") or []:
                if isinstance(v, dict) and (v.get("values") or v.get("facetParameter")):
                    walk([v], p)
                elif isinstance(v, dict) and v.get("id") and is_israel(str(v.get("descriptor") or "")):
                    found.setdefault(p, []).append(v["id"])
    walk(facets, None)
    for p in ("locationCountry", "Location_Country", "locationHierarchy1"):
        if p in found:
            return {p: found[p]}
    return found


def workday(tenant: str, wd: str, site: str) -> list:
    base = "https://%s.%s.myworkdayjobs.com/wday/cxs/%s/%s" % (tenant, wd, tenant, site)
    public = "https://%s.%s.myworkdayjobs.com/%s" % (tenant, wd, site)
    first = _slow_json(base + "/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
    if not isinstance(first, dict) or "jobPostings" not in first:
        raise SourceError("workday: unexpected answer for %s" % tenant)
    facets = _workday_israel_facets(first.get("facets"))
    body = {"appliedFacets": facets, "limit": 20, "offset": 0, "searchText": "" if facets else "Israel"}
    out, offset, total = [], 0, None
    while offset < 400:
        body["offset"] = offset
        data = _slow_json(base + "/jobs", body)
        posts = data.get("jobPostings") or []
        total = data.get("total") if total is None else total
        for j in posts:
            if not j.get("externalPath") or not j.get("title"):
                continue
            loc = j.get("locationsText") or ""
            if not facets and not is_israel(loc):
                continue                          # text search is fuzzy: keep only Israel
            out.append({
                "ext_id": j["externalPath"], "title": j["title"].strip(), "location": loc, "country": "IL",
                "remote": None, "url": public + j["externalPath"], "posted_at": _ago(j.get("postedOn")),
                "date_kind": "posted", "description": "", "dept": "",
                "detail": {"type": "workday", "url": base + j["externalPath"]},
            })
        offset += 20
        if not posts or offset >= (total or 0):
            break
    return out


def _workday_detail(job: dict) -> None:
    info = (_slow_json(job["detail"]["url"]) or {}).get("jobPostingInfo") or {}
    job["description"] = html_to_text(info.get("jobDescription"))
    extra = [info.get("location")] + [x for x in (info.get("additionalLocations") or []) if isinstance(x, str)]
    if any(extra):
        job["location"] = "; ".join(x for x in extra if x)
    if info.get("startDate"):
        job["posted_at"] = _date(info["startDate"]) or job.get("posted_at")
    if (info.get("remoteType") or "").lower().startswith("remote"):
        job["location"] += " (Remote)"


# ---- Oracle Recruiting (Fortinet, Akamai)

def oracle(host: str, site: str, location_id: str = "", public: str = "") -> list:
    public = public or "https://%s/hcmUI/CandidateExperience/en/sites/%s" % (host, site)
    out, offset = [], 0
    while offset < 300:
        finder = "findReqs;siteNumber=%s,facetsList=LOCATIONS%%3BTITLES,limit=25,offset=%d%s,sortBy=POSTING_DATES_DESC" % (
            site, offset, (",locationId=%s" % location_id) if location_id else "")
        data = _slow_json("https://%s/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                          "&expand=requisitionList.secondaryLocations&finder=%s" % (host, finder))
        items = (data.get("items") or [{}])[0] if isinstance(data, dict) else {}
        reqs = items.get("requisitionList") or []
        for j in reqs:
            if not j.get("Id") or not j.get("Title"):
                continue
            out.append({
                "ext_id": str(j["Id"]), "title": j["Title"].strip(), "location": j.get("PrimaryLocation") or "",
                "country": j.get("PrimaryLocationCountry") or "", "remote": "remote" in (j.get("WorkplaceType") or "").lower(),
                "url": "%s/job/%s" % (public.rstrip("/"), j["Id"]), "posted_at": _date(j.get("PostedDate")),
                "date_kind": "posted", "description": "", "dept": j.get("JobFamily") or "",
                "detail": {"type": "oracle", "url": "https://%s/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                                                    "?expand=all&onlyData=true&finder=ById;Id=%%22%s%%22,siteNumber=%s" % (host, j["Id"], site)},
            })
        offset += 25
        if len(reqs) < 25 or offset >= int(items.get("TotalJobsCount") or 0):
            break
    return out


def _oracle_detail(job: dict) -> None:
    data = _slow_json(job["detail"]["url"])
    it = (data.get("items") or [{}])[0]
    parts = [("", it.get("ExternalDescriptionStr")), ("Responsibilities", it.get("ExternalResponsibilitiesStr")),
             ("Qualifications", it.get("ExternalQualificationsStr"))]
    job["description"] = "\n".join(("%s:\n" % h if h else "") + html_to_text(v) for h, v in parts if v)
    if it.get("Category"):
        job["dept"] = it["Category"]


# ---- Amazon

def amazon() -> list:
    out, offset = [], 0
    while offset < 500:
        data = net.polite_json("https://www.amazon.jobs/en/search.json?country=ISR&result_limit=100&offset=%d" % offset, timeout=60)
        jobs = data.get("jobs") or []
        for j in jobs:
            if not j.get("id_icims") or not j.get("title"):
                continue
            body = [html_to_text(j.get("description")),
                    "Basic qualifications (required):\n" + html_to_text(j.get("basic_qualifications")),
                    "Preferred qualifications (advantage):\n" + html_to_text(j.get("preferred_qualifications"))]
            out.append({
                "ext_id": str(j["id_icims"]), "title": j["title"].strip(),
                "location": j.get("normalized_location") or j.get("location") or "", "country": "IL", "remote": None,
                "url": "https://www.amazon.jobs" + (j.get("job_path") or ""), "posted_at": _date(j.get("posted_date")),
                "date_kind": "posted", "description": "\n".join(body), "dept": j.get("job_category") or "",
                "company": j.get("company_name") or "",
            })
        offset += 100
        if len(jobs) < 100 or offset >= int(data.get("hits") or 0):
            break
    return out


# ---- BambooHR

def bamboohr(tenant: str) -> list:
    data = net.polite_json("https://%s.bamboohr.com/careers/list" % quote(tenant))
    out = []
    for j in data.get("result") or []:
        if not j.get("id") or not j.get("jobOpeningName"):
            continue
        loc, ats = j.get("location") or {}, j.get("atsLocation") or {}
        place = ", ".join(x for x in (loc.get("city") or ats.get("city"), loc.get("state") or ats.get("state"), ats.get("country")) if x)
        remote = bool(j.get("isRemote")) or str(j.get("locationType")) == "1"
        out.append({
            "ext_id": str(j["id"]), "title": j["jobOpeningName"].strip(), "location": place + (" (Remote)" if remote else ""),
            "country": "", "remote": remote, "url": "https://%s.bamboohr.com/careers/%s" % (tenant, j["id"]),
            "posted_at": None, "date_kind": "posted", "description": "", "dept": j.get("departmentLabel") or "",
            "detail": {"type": "bamboohr", "url": "https://%s.bamboohr.com/careers/%s/detail" % (tenant, j["id"])},
        })
    return out


def _bamboohr_detail(job: dict) -> None:
    o = ((net.polite_json(job["detail"]["url"]).get("result") or {}).get("jobOpening") or {})
    job["description"] = html_to_text(o.get("description"))
    loc = o.get("location") or {}
    place = ", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("addressCountry")) if x)
    if place:
        job["location"] = place + (" (Remote)" if job.get("remote") else "")
    job["posted_at"] = _date(o.get("datePosted"))
    if o.get("jobOpeningShareUrl"):
        job["url"] = o["jobOpeningShareUrl"]


# ---- Rippling

def rippling(board: str) -> list:
    data = net.polite_json("https://api.rippling.com/platform/api/ats/v1/board/%s/jobs" % quote(board))
    out, seen = [], {}
    for j in data if isinstance(data, list) else []:
        jid = j.get("uuid") or j.get("id")
        if not jid or not j.get("name"):
            continue
        if jid in seen:                       # the same job is listed once per location
            place = (j.get("workLocation") or {}).get("label") or ""
            if place and place not in seen[jid]["location"]:
                seen[jid]["location"] += "; " + place
            continue
        seen[jid] = {"location": ""}
        out.append({
            "ext_id": str(jid), "title": j["name"].strip(), "location": (j.get("workLocation") or {}).get("label") or "",
            "country": "", "remote": None, "url": j.get("url") or "https://ats.rippling.com/%s/jobs/%s" % (board, jid),
            "posted_at": None, "date_kind": "posted", "description": "", "dept": (j.get("department") or {}).get("label") or "",
            "detail": {"type": "rippling", "url": "https://api.rippling.com/platform/api/ats/v1/board/%s/jobs/%s" % (quote(board), jid)},
        })
        seen[jid] = out[-1]
    return out


def _rippling_detail(job: dict) -> None:
    d = net.polite_json(job["detail"]["url"])
    desc = d.get("description") or {}
    job["description"] = html_to_text(desc.get("role")) if isinstance(desc, dict) else html_to_text(desc)
    locs = [x for x in (d.get("workLocations") or []) if isinstance(x, str)]
    if locs:
        job["location"] = "; ".join(locs)
    job["posted_at"] = _ts(d.get("createdOn"))


# ---- Recruitee, Workable, SmartRecruiters

def recruitee(tenant: str) -> list:
    data = net.polite_json("https://%s.recruitee.com/api/offers/" % quote(tenant))
    out = []
    for j in data.get("offers") or []:
        if not j.get("id") or not j.get("title"):
            continue
        out.append({
            "ext_id": str(j["id"]), "title": j["title"].strip(), "location": j.get("location") or j.get("city") or "",
            "country": j.get("country_code") or "", "remote": bool(j.get("remote")),
            "url": j.get("careers_url") or "", "posted_at": _date(j.get("published_at") or j.get("created_at")),
            "date_kind": "posted", "dept": j.get("department") or "",
            "description": html_to_text(j.get("description")) + "\nRequirements:\n" + html_to_text(j.get("requirements")),
        })
    return out


def workable(account: str) -> list:
    data = net.polite_json("https://apply.workable.com/api/v1/widget/accounts/%s?details=true" % quote(account))
    out = []
    for j in data.get("jobs") or []:
        if not j.get("shortcode") or not j.get("title"):
            continue
        place = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        out.append({
            "ext_id": j["shortcode"], "title": j["title"].strip(),
            "location": place + (" (Remote)" if j.get("telecommuting") else ""), "country": "",
            "remote": bool(j.get("telecommuting")), "url": j.get("url") or j.get("shortlink") or "",
            "posted_at": _date(j.get("published_on") or j.get("created_at")), "date_kind": "posted",
            "description": html_to_text(j.get("description")), "dept": j.get("department") or "",
        })
    return out


def smartrecruiters(company: str, country: str = "il") -> list:
    out, offset = [], 0
    while offset < 400:
        data = net.polite_json("https://api.smartrecruiters.com/v1/companies/%s/postings?limit=100&offset=%d%s" % (
            quote(company), offset, ("&country=" + country) if country else ""))
        rows = data.get("content") or []
        for j in rows:
            if not j.get("id") or not j.get("name"):
                continue
            loc = j.get("location") or {}
            out.append({
                "ext_id": str(j["id"]), "title": j["name"].strip(),
                "location": (loc.get("fullLocation") or loc.get("city") or "") + (" (Remote)" if loc.get("remote") else ""),
                "country": (loc.get("country") or "").upper(), "remote": bool(loc.get("remote")),
                "url": "https://jobs.smartrecruiters.com/%s/%s" % (company, j["id"]),
                "posted_at": _ts(j.get("releasedDate")), "date_kind": "posted", "description": "",
                "dept": (j.get("department") or {}).get("label") or (j.get("function") or {}).get("label") or "",
                "detail": {"type": "smartrecruiters", "url": j.get("ref") or
                           "https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (company, j["id"])},
            })
        offset += 100
        if len(rows) < 100 or offset >= int(data.get("totalFound") or 0):
            break
    return out


def _sr_detail(job: dict) -> None:
    d = net.polite_json(job["detail"]["url"])
    sections = ((d.get("jobAd") or {}).get("sections") or {})
    parts = []
    for key in ("jobDescription", "qualifications", "additionalInformation"):
        sec = sections.get(key) or {}
        if sec.get("text"):
            parts.append("%s:\n%s" % (sec.get("title") or key, html_to_text(sec["text"])))
    job["description"] = "\n".join(parts)
    if d.get("postingUrl"):
        job["url"] = d["postingUrl"]


# ---- company feeds in their own JSON format (described by a small mapping)

def _dig(obj, path):
    for part in (path or "").split("."):
        if not part:
            continue
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def jsonfeed(cfg: dict) -> list:
    from . import store
    ckey = "sweep:json:" + cfg["url"]
    if cfg.get("hours"):                          # a large feed: read every few hours, not every scan
        cached = store.kv_get(ckey)
        if cached and store.now() - cached["at"] < int(cfg["hours"]) * 3600:
            return cached["jobs"]
    rows = []
    if cfg.get("page_size"):                      # feeds that hand out a fixed number of rows per request
        size, seen = int(cfg["page_size"]), set()
        for n in range(int(cfg.get("max_pages", 20))):
            data = net.polite_json(cfg["url"] + cfg["page_tpl"].replace("{size}", str(size)).replace("{skip}", str(n * size)), timeout=120)
            part = _dig(data, cfg.get("list", "")) if cfg.get("list") else data
            if not isinstance(part, list):
                raise SourceError("feed: unexpected answer from %s" % net.redact(cfg["url"]))
            fresh = [r for r in part if isinstance(r, dict) and str(_dig(r, cfg["id"])) not in seen]
            seen.update(str(_dig(r, cfg["id"])) for r in fresh)
            rows += fresh
            if len(part) < size or not fresh:
                break
    else:
        data = net.polite_json(cfg["url"], timeout=90)
        rows = _dig(data, cfg.get("list", "")) if cfg.get("list") else data
    if not isinstance(rows, list):
        raise SourceError("feed: unexpected answer from %s" % net.redact(cfg["url"]))
    out = []
    for j in rows:
        if not isinstance(j, dict):
            continue
        jid, title = _dig(j, cfg["id"]), _dig(j, cfg["title"])
        if jid in (None, "") or not title:
            continue
        body = []
        for label, path in cfg.get("desc", []):
            v = _dig(j, path)
            if v and str(v) != "None":
                body.append(("%s:\n" % label if label else "") + html_to_text(v))
        place = ", ".join(str(_dig(j, p)) for p in cfg.get("loc", []) if _dig(j, p) and str(_dig(j, p)) != "None")
        link = _dig(j, cfg["link"]) if cfg.get("link") else ""
        if not link and cfg.get("link_tpl"):
            link = cfg["link_tpl"].replace("{id}", quote(str(jid)))
        title = html_to_text(str(title))
        if cfg.get("code") and _dig(j, cfg["code"]):
            title = "%s [#%s]" % (title, _dig(j, cfg["code"]))
        out.append({
            "ext_id": str(jid), "title": title, "location": place, "country": cfg.get("country", ""), "remote": None,
            "url": link or cfg.get("home", ""), "posted_at": _date(str(_dig(j, cfg["date"]) or "")) if cfg.get("date") else None,
            "date_kind": cfg.get("date_kind", "posted"), "description": "\n".join(body), "dept": str(_dig(j, cfg.get("dept", "")) or "") if cfg.get("dept") else "",
            "strict": bool(cfg.get("strict")),
        })
    if cfg.get("hours"):
        store.kv_set(ckey, {"at": store.now(), "jobs": out})
    return out


# ---- XML job feeds (Google publishes one)

def xmlfeed(cfg: dict) -> list:
    """<jobs><job><jobid/><title/><url/><description/><published/><locations><location><city/><country/>…"""
    import xml.etree.ElementTree as ET
    from . import store
    ckey = "sweep:xml:" + cfg["url"]
    cached = store.kv_get(ckey)
    if cached and store.now() - cached["at"] < int(cfg.get("hours", 2)) * 3600:
        return cached["jobs"]                     # a multi-megabyte file: fetched every two hours, not every scan
    if not net.allowed(cfg["url"]):
        raise net.NotAllowed("robots.txt does not allow reading %s" % cfg["url"])
    status, body = net.fetch(cfg["url"], timeout=180, retries=1)
    if status != 200:
        raise net.HttpError(status, cfg["url"], body[:3000].decode("utf-8", "replace"))
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise SourceError("the job feed is not valid XML (%s)" % e)

    def first(el, *names):
        for n in names:
            x = el.find(n)
            if x is not None and (x.text or "").strip():
                return x.text.strip()
        return ""

    out = []
    for el in root.iter(cfg.get("item", "job")):
        jid, title = first(el, "jobid", "id", "guid", "referencenumber"), first(el, "title", "name")
        if not jid or not title:
            continue
        places = []
        for loc in el.iter("location"):
            parts = [((loc.find(t).text or "").strip() if loc.find(t) is not None else "") for t in ("city", "state", "country")]
            text = ", ".join(x for x in parts if x) or (loc.text or "").strip()
            if text:
                places.append(text)
        if not places:
            places = [x for x in (", ".join(y for y in (first(el, "city"), first(el, "country")) if y),) if x]
        local = [x for x in places if is_israel(x)]
        if cfg.get("country") == "IL" and not local:
            continue
        remote = first(el, "isRemote", "remote").lower() in ("true", "yes", "1")
        out.append({
            "ext_id": jid, "title": title, "location": "; ".join(local or places) + (" (Remote)" if remote else ""),
            "country": cfg.get("country", ""), "remote": None, "url": first(el, "url", "link") or cfg.get("home", ""),
            "posted_at": _date(first(el, "published", "date", "pubDate", "posted")), "date_kind": "posted",
            "description": html_to_text(first(el, "description", "content", "summary")), "dept": first(el, "category") or
            ", ".join((c.text or "").strip() for c in el.iter("category") if (c.text or "").strip())[:80],
        })
    if not out and not cfg.get("may_be_empty"):
        raise SourceError("the job feed has no jobs for Israel")
    store.kv_set(ckey, {"at": store.now(), "jobs": out})
    return out


# ---- Phenom careers sites (Cisco, GE HealthCare): the search page carries its results as data

def _json_after(text: str, marker: str):
    i = text.find(marker)
    if i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[i + len(marker):].lstrip(" :"))[0]
    except ValueError:
        return None


def phenom(base: str, keyword: str = "Israel") -> list:
    out, seen, start, total = [], set(), 0, None
    while start < 400:
        html = net.polite_text("%s/search-results?keywords=%s&from=%d&s=1" % (base, quote(keyword), start), timeout=60)
        block = _json_after(html, '"eagerLoadRefineSearch"')
        if not isinstance(block, dict):
            if start == 0:
                raise SourceError("could not find the job data inside the page")
            break
        jobs = ((block.get("data") or {}).get("jobs")) or []
        total = int(block.get("totalHits") or 0) if total is None else total
        for j in jobs:
            jid, title = str(j.get("jobId") or j.get("reqId") or ""), (j.get("title") or "").strip()
            if not jid or not title or jid in seen:
                continue
            seen.add(jid)
            places = [x for x in (j.get("multi_location") or []) if isinstance(x, str)] or \
                [", ".join(x for x in (j.get("city"), j.get("country")) if x)]
            local = [x for x in places if is_israel(x)]
            if not local and (j.get("country") or "") != "Israel":
                continue
            teaser = ((j.get("ml_job_parser") or {}).get("descriptionTeaser")) or j.get("descriptionTeaser") or ""
            skills = ", ".join(x for x in (j.get("ml_skills") or []) if isinstance(x, str))
            out.append({
                "ext_id": jid, "title": title, "location": "; ".join(local or places), "country": "IL", "remote": None,
                "url": "%s/job/%s/%s" % (base, jid, re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")),
                "posted_at": _date(str(j.get("postedDate") or j.get("dateCreated") or "")), "date_kind": "posted",
                "description": "", "dept": j.get("category") or "",
                "teaser": (teaser + ("\nSkills named in the posting: " + skills if skills else "")).strip(),
                "detail": {"type": "phenom", "url": "%s/job/%s/%s" % (base, jid, re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-"))},
            })
        start += 10
        if not jobs or start >= (total or 0):
            break
    return out


def _phenom_detail(job: dict) -> None:
    html = net.polite_text(job["detail"]["url"], timeout=60)
    block = _json_after(html, '"jobDetail"')
    data = (((block or {}).get("data") or {}).get("job")) if isinstance(block, dict) else None
    text = html_to_text((data or {}).get("description") or "")
    if len(text) < 200:
        from . import pages
        pages.detail(job)
        return
    job["description"] = text


# ---- Eightfold (NVIDIA, Microsoft, Applied Materials, Autodesk, HP)

def eightfold(host: str, domain: str, location: str = "Israel") -> list:
    """The search behind an Eightfold careers site. Their robots.txt allows /api/pcsx.

    Ten jobs come per request, so a big employer is read in full only every three hours; in between,
    one request checks whether the newest jobs or the total changed."""
    from . import store
    base = "https://%s/api/pcsx/search?domain=%s&query=&location=%s&sort_by=timestamp&start=" % (host, quote(domain), quote(location))

    def page(start):
        data = ((_slow_json(base + str(start)) or {}).get("data")) or {}
        return [p for p in (data.get("positions") or []) if isinstance(p, dict)], int(data.get("count") or 0)

    first, count = page(0)
    ckey = "sweep:eightfold:" + host
    cached = store.kv_get(ckey)
    if cached and store.now() - cached["at"] < 3 * 3600 and cached["count"] == count \
            and all(str(p.get("id")) in cached["ids"] for p in first):
        return cached["jobs"]
    rows, start = list(first), 10
    while start < min(count, 800) and len(rows) >= start:
        more, _ = page(start)
        if not more:
            break
        rows += more
        start += 10
    out, seen = [], set()
    for p in rows:
        pid, title = str(p.get("id") or ""), (p.get("name") or "").strip()
        if not pid or not title or pid in seen:
            continue
        seen.add(pid)
        places = [x for x in (p.get("locations") or []) if isinstance(x, str)]
        std = [x for x in (p.get("standardizedLocations") or []) if isinstance(x, str)]
        local = [x for x in places if is_israel(x)]
        if not local and not any(x.strip() == "IL" or x.strip().endswith((", IL", "Israel")) for x in std):
            continue                              # the location search is fuzzy: keep only Israel
        out.append({
            "ext_id": pid, "title": title, "location": "; ".join(local or places or std), "country": "IL", "remote": None,
            "url": "https://%s/careers/job/%s" % (host, pid), "posted_at": int(p["postedTs"]) if p.get("postedTs") else None,
            "date_kind": "posted", "description": "", "dept": p.get("department") or "",
            "detail": {"type": "eightfold",
                       "url": "https://%s/api/pcsx/position_details?position_id=%s&domain=%s&hl=en" % (host, pid, quote(domain))},
        })
    store.kv_set(ckey, {"at": store.now(), "count": count, "ids": [str(p.get("id")) for p in rows], "jobs": out})
    return out


def _eightfold_detail(job: dict) -> None:
    d = ((_slow_json(job["detail"]["url"]) or {}).get("data")) or {}
    job["description"] = html_to_text(d.get("jobDescription"))
    if (d.get("workLocationOption") or "").lower() == "remote":
        job["location"] += " (Remote)"


# ---- job data embedded in a page's scripts (Unity)

def embedded(cfg: dict) -> list:
    """Jobs that a careers page carries as data inside its scripts. cfg["rx"] has named groups
    title, url and optionally id, loc, dept; it is applied to the page with JSON escaping removed."""
    html = net.polite_text(cfg["url"], timeout=60)
    flat = html.replace('\\"', '"').replace("\\u0026", "&").replace("\\/", "/")
    out, seen = [], set()
    for m in re.finditer(cfg["rx"], flat):
        g = m.groupdict()
        url, title = g.get("url") or "", html_to_text(g.get("title") or "").strip()
        if not url or not title or url in seen:
            continue
        loc = re.sub(r'["\[\]]', "", g.get("loc") or "").replace(",", ", ").replace(",  ", ", ")
        if cfg.get("country") == "IL" and loc and not is_israel(loc):
            continue
        seen.add(url)
        job = {"ext_id": (g.get("id") or urlparse(url).path)[-160:], "title": title, "location": loc,
               "country": cfg.get("country", ""), "remote": None, "url": url, "posted_at": None, "date_kind": "posted",
               "description": "", "dept": g.get("dept") or "", "detail": {"type": "page", "url": url}}
        wd = re.match(r"^https://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+)$", url)
        if wd:
            job["detail"] = {"type": "workday", "url": "https://%s.%s.myworkdayjobs.com/wday/cxs/%s/%s%s" % (
                wd.group(1), wd.group(2), wd.group(1), wd.group(3), wd.group(4))}
        out.append(job)
    if not out and not cfg.get("may_be_empty"):
        raise SourceError("could not find the job data inside the page")
    return out


# ---- Startup Jobs (startup.jobs): its public MCP endpoint, free tier = jobs of the last 14 days

_MCP = {}
_MCP_LAST = {}
_MCP_LOCK = threading.Lock()


def mcp_call(endpoint: str, method: str, params=None, notify: bool = False):
    """One JSON-RPC call to a public MCP server over HTTP (opens a session first)."""
    import urllib.request
    if not net.allowed(endpoint):
        raise net.NotAllowed("robots.txt does not allow reading %s" % endpoint)

    def rpc(payload, session):
        req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), method="POST")
        head = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": net.UA}
        if session:
            head["Mcp-Session-Id"] = session
        for k, v in head.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=40, context=net._context()) as r:
                sid = r.headers.get("Mcp-Session-Id")
                body = r.read().decode("utf-8", "replace")
        except OSError as e:                       # HTTPError and URLError are both OSError
            if getattr(e, "code", None):
                raise net.HttpError(e.code, endpoint, "")
            raise ConnectionError("network error for %s: %s" % (endpoint, e))
        if body.lstrip().startswith("{"):
            return sid, json.loads(body)
        for line in body.splitlines():            # server-sent events: the answer is on a "data:" line
            if line.startswith("data:"):
                try:
                    return sid, json.loads(line[5:].strip())
                except ValueError:
                    continue
        return sid, {}

    with _MCP_LOCK:                              # a free public service: one request every few seconds at most
        wait = _MCP_LAST.get(endpoint, 0) + 3.0 - time.time()
        if wait > 0:
            time.sleep(wait)
        _MCP_LAST[endpoint] = time.time()
    state = _MCP.get(endpoint)
    if not state or time.time() - state["at"] > 600:
        sid, _ = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "jobagent", "version": "1.0"}}}, None)
        try:
            rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
        except Exception:                        # noqa: BLE001 - servers answer this with an empty body
            pass
        state = _MCP[endpoint] = {"sid": sid, "at": time.time(), "n": 1}
    state["n"] += 1
    _, answer = rpc({"jsonrpc": "2.0", "id": state["n"], "method": method, "params": params or {}}, state["sid"])
    if isinstance(answer, dict) and answer.get("error"):
        raise SourceError("the job server answered: %s" % str(answer["error"])[:160])
    return (answer or {}).get("result") or {}


def _mcp_payload(result):
    """The data of a tool answer: structured if given, else the JSON inside its text."""
    if isinstance(result.get("structuredContent"), (dict, list)):
        return result["structuredContent"]
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            try:
                return json.loads(c.get("text") or "")
            except ValueError:
                continue
    return None


def _rows_with_title(payload):
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict) and (x.get("title") or x.get("name"))]
    if isinstance(payload, dict):
        for k in ("jobs", "results", "items", "data"):
            rows = _rows_with_title(payload.get(k)) if isinstance(payload.get(k), (list, dict)) else []
            if rows:
                return rows
    return []


def _name_of(v) -> str:
    if isinstance(v, dict):
        if v.get("city") or v.get("country"):     # a place: {"city", "state", "country", "country_code"}
            return ", ".join(str(x) for x in (v.get("city"), v.get("country") or v.get("country_code")) if x)
        return str(v.get("name") or v.get("title") or v.get("slug") or "")
    if isinstance(v, list):
        return ", ".join(x for x in (_name_of(i) for i in v) if x)
    return str(v or "")


STARTUP_JOBS = "https://api.startup.jobs/mcp"


def startupjobs(cfg: dict) -> list:
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 14 * 86400))
    searches = cfg.get("searches") or [
        {"country": "IL"},
        {"workplace_type": "remote", "q": "software engineer", "_pages": 1},
        {"workplace_type": "remote", "q": "developer", "_pages": 1},
    ]
    out, seen = [], set()
    for s in searches:
        args = {k: v for k, v in s.items() if not k.startswith("_")}
        args.update(limit=50, posted_after=since)
        cursor, pages = None, int(s.get("_pages", 4))
        while pages > 0:
            pages -= 1
            if cursor:
                args["cursor"] = cursor
            payload = _mcp_payload(mcp_call(STARTUP_JOBS, "tools/call", {"name": "search_jobs", "arguments": args}))
            rows = _rows_with_title(payload)
            for j in rows:
                jid = j.get("id")
                title = str(j.get("title") or j.get("name") or "").strip()
                if jid in (None, "") or not title or jid in seen:
                    continue
                seen.add(jid)
                place = _name_of(j.get("location") or j.get("locations") or j.get("city") or "")
                country = _name_of(j.get("country") or j.get("country_code") or "")
                if isinstance(j.get("location"), dict):
                    country = ""                  # already part of the place
                remote = str(j.get("workplace_type") or "").lower() == "remote" or bool(j.get("remote"))
                out.append({
                    "ext_id": str(jid), "title": title, "company": _name_of(j.get("company") or j.get("company_name") or ""),
                    "location": ", ".join(x for x in (place, country if country and country not in place else "") if x)
                                + (" (Remote)" if remote and "remote" not in place.lower() else ""),
                    "country": "IL" if s.get("country") == "IL" and not remote else "", "remote": True if remote else None,
                    "url": str(j.get("url") or j.get("startup_jobs_url") or j.get("link") or "https://startup.jobs/"),
                    "posted_at": _date(str(j.get("published_at") or j.get("posted_at") or j.get("created_at") or j.get("date") or "")),
                    "date_kind": "posted", "description": "", "dept": _name_of(j.get("role") or ""), "strict": True,
                    "detail": {"type": "startupjobs", "id": jid},
                })
            cursor = payload.get("next_cursor") if isinstance(payload, dict) else None
            if not cursor or not rows:
                break
    return out


def _startupjobs_detail(job: dict) -> None:
    payload = _mcp_payload(mcp_call(STARTUP_JOBS, "tools/call", {"name": "get_job", "arguments": {"id": job["detail"]["id"]}}))
    data = payload.get("job") if isinstance(payload, dict) and isinstance(payload.get("job"), dict) else payload
    best = ""
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, str) and re.search(r"description|content|body|text", k, re.I) and len(v) > len(best):
                best = v
        if data.get("url") and job.get("url", "").rstrip("/") == "https://startup.jobs":
            job["url"] = str(data["url"])
    job["description"] = html_to_text(best)


# ---- dispatch

def detect_more(url: str):
    """Recognise the additional hiring systems from a link."""
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    q = parse_qs(u.query)
    m = re.match(r"^([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$", host)
    if m:
        parts = [p for p in u.path.split("/") if p]
        if parts[:2] == ["wday", "cxs"] and len(parts) >= 4:
            site = parts[3]
        else:
            parts = [p for p in parts if not re.match(r"^[a-z]{2}-[A-Z]{2}$", p)]
            site = parts[0] if parts else ""
        if site:
            return {"ats": "workday", "board": "%s/%s" % (m.group(1), site), "region": "",
                    "extra": {"tenant": m.group(1), "wd": m.group(2), "site": site}}
    if host.endswith(".bamboohr.com") and host.split(".")[0] not in ("www", "app", "staticfe"):
        return {"ats": "bamboohr", "board": host.split(".")[0], "region": "", "extra": {}}
    if host.endswith(".recruitee.com"):
        return {"ats": "recruitee", "board": host.split(".")[0], "region": "", "extra": {}}
    m = re.match(r"^/(?:api/v\d/(?:widget/)?accounts/)?([A-Za-z0-9_-]+)", u.path)
    if host == "apply.workable.com" and m and m.group(1) not in ("j", "api"):
        return {"ats": "workable", "board": m.group(1), "region": "", "extra": {}}
    m = re.match(r"^/([A-Za-z0-9_-]+)", u.path)
    if host == "ats.rippling.com" and m:
        return {"ats": "rippling", "board": m.group(1), "region": "", "extra": {}}
    m = re.match(r"^/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_-]+)", u.path)
    if host.endswith(".oraclecloud.com") and m:
        return {"ats": "oracle", "board": "%s/%s" % (host, m.group(1)), "region": "",
                "extra": {"host": host, "site": m.group(1), "locationId": (q.get("locationId") or [""])[0]}}
    m = re.match(r"^/(?:v1/companies/)?([A-Za-z0-9_-]+)", u.path)
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com", "api.smartrecruiters.com") and m:
        return {"ats": "smartrecruiters", "board": m.group(1), "region": "", "extra": {"country": "il"}}
    if host == "www.amazon.jobs":
        return {"ats": "amazon", "board": "israel", "region": "", "extra": {}}
    if (u.path.startswith("/api/pcsx/") or u.path.rstrip("/") == "/careers") and q.get("domain"):
        return {"ats": "eightfold", "board": host, "region": "", "extra": {"host": host, "domain": q["domain"][0]}}
    return None


LIST_ONLY = {"workday": _workday_detail, "oracle": _oracle_detail, "bamboohr": _bamboohr_detail,
             "rippling": _rippling_detail, "smartrecruiters": _sr_detail, "eightfold": _eightfold_detail, "phenom": _phenom_detail,
             "startupjobs": _startupjobs_detail}


def fetch_detail(job: dict) -> None:
    """Fill in the description of a job that came from a list without one."""
    kind = (job.get("detail") or {}).get("type")
    if kind == "page":
        from . import pages
        pages.detail(job)
    elif kind in LIST_ONLY:
        LIST_ONLY[kind](job)
    job.pop("detail", None)


_basic_fetch_board = fetch_board


def fetch_board(ats: str, board: str, region: str = "", extra=None, content: bool = True) -> list:  # noqa: F811
    extra = extra or {}
    if ats in SUPPORTED:
        return _basic_fetch_board(ats, board, region, extra, content)
    if ats == "workday":
        return workday(extra["tenant"], extra["wd"], extra["site"])
    if ats == "oracle":
        return oracle(extra["host"], extra["site"], extra.get("locationId", ""), extra.get("public", ""))
    if ats == "amazon":
        return amazon()
    if ats == "bamboohr":
        return bamboohr(board)
    if ats == "rippling":
        return rippling(board)
    if ats == "recruitee":
        return recruitee(board)
    if ats == "workable":
        return workable(board)
    if ats == "smartrecruiters":
        return smartrecruiters(board, extra.get("country", "il"))
    if ats == "jsonfeed":
        return jsonfeed(extra)
    if ats == "eightfold":
        return eightfold(extra["host"], extra["domain"], extra.get("location", "Israel"))
    if ats == "embedded":
        return embedded(extra)
    if ats == "xmlfeed":
        return xmlfeed(extra)
    if ats == "phenom":
        return phenom(extra["base"], extra.get("keyword", "Israel"))
    if ats == "startupjobs":
        return startupjobs(extra)
    if ats == "page":
        from . import pages
        return pages.read(extra)
    raise SourceError("unsupported source: %s" % ats)


ALL_KINDS = SUPPORTED + ("workday", "oracle", "amazon", "bamboohr", "rippling", "recruitee", "workable",
                         "smartrecruiters", "jsonfeed", "page", "eightfold", "embedded", "startupjobs", "xmlfeed", "phenom")
