"""Reader for careers pages that have no job feed: the company's own website.

It fetches the page (if robots.txt allows), collects the links, and asks the AI once which of them are
job postings. The answer is remembered and the AI is asked again only when the page's links change.
"""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urldefrag, urljoin, urlparse

from . import ai, net, store
from .sources import SourceError, _date
from .text import html_to_text, norm

SKIP_HOSTS = re.compile(r"^(?:(?:[a-z-]+\.)?(?:facebook|twitter|instagram|youtube|tiktok|linkedin|whatsapp|github|medium|"
                        r"glassdoor|trustpilot|vimeo)\.com|x\.com|t\.me|t\.co|wa\.me|g2\.com|play\.google\.com|apps\.apple\.com|"
                        r"itunes\.apple\.com|maps\.google\.com|goo\.gl|youtu\.be)$", re.I)
SKIP_EXT = re.compile(r"\.(?:pdf|png|jpe?g|gif|svg|webp|zip|docx?|mp4|ico|css|js)(?:\?|$)", re.I)
_A = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
_HREF = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)
_CHROME = re.compile(r"<(script|style|noscript|svg|nav|header|footer|form|template)\b.*?</\1>", re.I | re.S)


_GENERIC = re.compile(r"^(?:view|see|read|learn|apply|details?|more|open|full|לפרטים|למשרה|הגש|קרא|עוד|للمزيد|تقدم)\b", re.I)


def page_text(html: str) -> str:
    text = html_to_text(_CHROME.sub(" ", html))
    return "\n".join(line for line in text.split("\n") if line.strip(" -•·|"))


def links_of(html: str, base: str) -> list:
    """Unique (text, absolute url) pairs worth showing to the AI."""
    out, seen = [], {}
    tag = re.search(r"""<base\b[^>]*href\s*=\s*["']([^"']+)""", html[:20000], re.I)
    root = urljoin(base, tag.group(1)) if tag else base      # the page may name its own base address
    cleaned = re.sub(r"<(script|style|noscript|svg)\b.*?</\1>", " ", html, flags=re.I | re.S)
    for attrs, inner in _A.findall(cleaned):
        m = _HREF.search(attrs)
        if not m:
            continue
        href = next(g for g in m.groups() if g is not None).strip().replace("&amp;", "&")
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        url = urldefrag(urljoin(root, href))[0]
        u = urlparse(url)
        if u.scheme not in ("http", "https") or SKIP_EXT.search(u.path):
            continue
        host = (u.hostname or "").lower()
        if SKIP_HOSTS.search(host[4:] if host.startswith("www.") else host):
            continue
        text = " · ".join(x.strip() for x in html_to_text(inner).split("\n") if x.strip())[:140]
        if not text:
            lab = re.search(r"""(?:aria-label|title)\s*=\s*["']([^"']+)""", attrs, re.I)
            text = lab.group(1).strip() if lab else ""
        if url in seen:
            old = out[seen[url]][0]
            if text and (not old or (_GENERIC.search(old) and not _GENERIC.search(text))):
                out[seen[url]] = (text, url)          # prefer the link text that names the job
            continue
        seen[url] = len(out)
        out.append((text, url))
    return [x for x in out if x[0]][:400]


def _index(value):
    """The AI may answer a link number as 12 or "12"."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _listing(url: str, cfg: dict, depth: int = 0) -> list:
    """Jobs found on one listing page (and, one level down, on the pages it points to)."""
    html = net.polite_text(url, timeout=40)
    text = page_text(html)
    links = links_of(html, url)
    if depth == 0:
        store.kv_set("pagechars:" + cfg.get("url", url), len(text))
    jobs = []
    pattern = cfg.get("link_pattern")
    if pattern:
        rx = re.compile(pattern)
        for t, u in links:
            if rx.search(u):
                jobs.append({"title": t.split(" · ")[0], "location": "", "url": u})
        return jobs
    digest = hashlib.sha1(("v2\n" + "\n".join("%s|%s" % x for x in sorted(links)) + "\n" + text[:3000]).encode("utf-8")).hexdigest()
    ckey = "page:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    cached = store.kv_get(ckey)
    if cached and cached.get("hash") == digest:
        answer = cached["answer"]
    else:
        if len(text) < 200 and len(links) < 5:
            raise SourceError("the page is built by JavaScript: there is no text or links to read")
        try:
            raw = ai.extract_jobs(text, links)
        except ai.AIError as e:
            raise SourceError("soft: AI not available to read the page (%s)" % e)
        answer = {"jobs": [], "more": []}
        for j in raw.get("jobs") or []:
            if not isinstance(j, dict) or not str(j.get("title") or "").strip():
                continue
            i = _index(j.get("link"))
            link = links[i][1] if i is not None and 0 <= i < len(links) else ""
            answer["jobs"].append({"title": str(j["title"]).strip()[:160], "location": str(j.get("location") or "")[:80], "url": link})
        for i in (raw.get("more") or [])[:8]:
            i = _index(i)
            if i is not None and 0 <= i < len(links):
                answer["more"].append(links[i][1])
        store.kv_set(ckey, {"hash": digest, "answer": answer, "at": store.now()})
    for j in answer["jobs"]:
        j = dict(j)
        if not j["url"]:
            # a job described on the listing page itself: keep the text that follows its title
            pos = text.find(j["title"])
            j["inline"] = text[max(0, pos): pos + 3000] if pos >= 0 else ""
            j["url"] = url
        jobs.append(j)
    if depth == 0:
        for more in answer["more"]:
            if more != url and urlparse(more).hostname == urlparse(url).hostname:
                try:
                    jobs += _listing(more, cfg, depth=1)
                except (net.HttpError, net.NotAllowed, ConnectionError, SourceError):
                    continue
    return jobs


def read(cfg: dict) -> list:
    """All jobs currently listed on a careers page. Descriptions are fetched later, only for new jobs."""
    base = cfg["url"]
    found, seen = [], set()
    pages = int(cfg.get("pages") or 1)
    for n in range(1, pages + 1):
        if n == 1:
            url = base
        elif cfg.get("page_tpl"):
            url = cfg["page_tpl"].replace("{n}", str(n))
        else:
            url = base + ("&" if "?" in base else "?") + "%s=%d" % (cfg.get("page_param", "page"), n)
        try:
            batch = _listing(url, cfg)
        except (net.HttpError, net.NotAllowed):
            if n == 1:
                raise
            break                                 # no such page: the list has ended
        fresh = [j for j in batch if (j["url"], j["title"]) not in seen]
        if n > 1 and not fresh:
            break
        for j in fresh:
            seen.add((j["url"], j["title"]))
            found.append(j)
    out = []
    for j in found:
        inline = j.get("inline")
        u = urlparse(j["url"])
        ext = "t:" + norm(j["title"]) if inline is not None else (u.path.rstrip("/") + ("?" + u.query if u.query and "utm" not in u.query else ""))
        job = {"ext_id": ext[-180:], "title": j["title"], "location": j.get("location") or "", "country": cfg.get("country", ""),
               "remote": None, "url": j["url"], "posted_at": None, "date_kind": "posted", "description": inline or "", "dept": ""}
        if inline is None:
            job["detail"] = {"type": "page", "url": j["url"]}
        elif not inline:
            job["description"] = "(The careers page lists this role without details.)"
        out.append(job)
    return out


def _jsonld(html: str):
    for m in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.I | re.S):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []):
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


_NOISE = re.compile(r"seo|meta|legal|footer|disclaim|privacy|cookie|consent|eeo|label|placeholder|tooltip|aria|help|error", re.I)
_WANTED = re.compile(r"descri|summary|qualif|responsib|require|about|content|body|duties|skills|overview", re.I)


def script_text(html: str) -> str:
    """Job text that a page carries as data inside its scripts (pages drawn by JavaScript)."""
    blobs = []
    for m in re.finditer(r"JSON\.parse\((\"(?:[^\"\\]|\\.)*\")\)", html):
        try:
            blobs.append(json.loads(json.loads(m.group(1))))
        except ValueError:
            continue
    for m in re.finditer(r"<script[^>]*(?:application/json|__NEXT_DATA__)[^>]*>(.*?)</script>", html, re.I | re.S):
        try:
            blobs.append(json.loads(m.group(1).strip()))
        except ValueError:
            continue
    found = []

    def walk(node, key=""):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, str(k))
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif isinstance(node, str) and len(node) > 60 and " " in node and _WANTED.search(key) and not _NOISE.search(key):
            text = html_to_text(node).strip()
            if text and "{" not in text and text not in found:
                found.append(text)

    for b in blobs:
        walk(b)
    return "\n\n".join(found)[:12000]


def detail(job: dict) -> None:
    """Read one job page."""
    html = net.polite_text(job["detail"]["url"], timeout=40)
    ld = _jsonld(html)
    text = page_text(html)
    if len(text) < 400 and not (ld and ld.get("description")):
        inner = script_text(html)
        if len(inner) > len(text):
            job["description"] = inner
            return
    if ld and ld.get("description"):
        body = html_to_text(ld["description"])
        if len(body) > 200:
            text = body
        job["posted_at"] = _date(str(ld.get("datePosted") or "")) or job.get("posted_at")
        loc = ld.get("jobLocation")
        loc = loc[0] if isinstance(loc, list) and loc else loc
        addr = (loc or {}).get("address") if isinstance(loc, dict) else None
        if isinstance(addr, dict) and not job.get("location"):
            job["location"] = ", ".join(str(x) for x in (addr.get("addressLocality"), addr.get("addressCountry")) if x and isinstance(x, str))
    else:
        pos = text.find(job["title"][:40])
        if pos > 300:
            text = text[pos - 100:]
    job["description"] = text[:12000]
