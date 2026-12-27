"""Small HTTP helper on the standard library, with retries. Tests replace `fetch`."""
from __future__ import annotations

import json
import ssl
import threading
import time
import re
from urllib.parse import urlparse
import urllib.error
import urllib.request

UA = "jobagent/1.0 (personal job alerts; one user)"
_ctx = None


class HttpError(Exception):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__("HTTP %s for %s" % (status, redact(url)))
        self.status = status
        self.body = body

    @property
    def security_check(self) -> bool:
        """The site answered with a "prove you are a browser" page instead of the content."""
        b = (self.body or "")[:3000]
        return any(x in b for x in ("Security Check", "Just a moment", "Verifying your browser", "Attention Required",
                                    "Security Checkpoint", "challenge-platform"))


def redact(url: str) -> str:
    """Never put tokens or keys into logs or messages."""
    import re
    url = re.sub(r"(/bot)[^/]+", r"\1***", url)
    return re.sub(r"([?&](?:token|key)=)[^&#]+", r"\1***", url)


def _context():
    global _ctx
    if _ctx is None:
        ctx = ssl.create_default_context()
        if not ctx.cert_store_stats().get("x509_ca"):
            # python.org builds on macOS ship without CA certificates
            try:
                import certifi  # type: ignore
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                try:
                    ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
                except Exception:
                    pass
        _ctx = ctx
    return _ctx


# Servers that only speak an older (still encrypted and certificate-checked) form of TLS than Python offers by default.
LEGACY_TLS_HOSTS = {"merkava.mrp.gov.il"}
_legacy_ctx = None


def _context_for(url: str):
    global _legacy_ctx
    if (urlparse(url).hostname or "").lower() not in LEGACY_TLS_HOSTS:
        return _context()
    if _legacy_ctx is None:
        ctx = ssl.create_default_context()
        if not ctx.cert_store_stats().get("x509_ca"):
            try:
                import certifi  # type: ignore
                ctx = ssl.create_default_context(cafile=certifi.where())
            except Exception:
                try:
                    ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
                except Exception:
                    pass
        try:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        except ssl.SSLError:
            pass
        _legacy_ctx = ctx
    return _legacy_ctx


def _raw(url, data=None, headers=None, timeout=30, method=None):
    if not url.isascii():                        # addresses with accented or Hebrew letters must be percent-encoded
        from urllib.parse import quote
        url = quote(url, safe=":/?#[]@!$&'()*+,;=%~-._")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("User-Agent", UA)
    req.add_header("Accept", "application/json, text/html;q=0.8, */*;q=0.5")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_context_for(url)) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read()
        except Exception:
            pass
        return e.code, body


def fetch(url, data=None, headers=None, timeout=30, method=None, retries=2):
    """Return (status, bytes). Retries network errors, 429 and 5xx."""
    delay = 1.5
    last = None
    for attempt in range(retries + 1):
        try:
            status, body = _raw(url, data, headers, timeout, method)
            if status in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(delay)
                delay *= 2.5
                continue
            return status, body
        except (urllib.error.URLError, OSError, ssl.SSLError) as e:
            last = e
            if attempt < retries:
                time.sleep(delay)
                delay *= 2.5
    raise ConnectionError("network error for %s: %s" % (redact(url), last))


def get_text(url, timeout=30, headers=None, retries=2) -> str:
    status, body = fetch(url, headers=headers, timeout=timeout, retries=retries)
    if status != 200:
        raise HttpError(status, url, body[:3000].decode("utf-8", "replace"))
    return body.decode("utf-8", "replace")


def get_json(url, timeout=30, headers=None, retries=2):
    text = get_text(url, timeout, headers, retries)
    try:
        return json.loads(text)
    except ValueError:
        raise HttpError(200, url, "not JSON: " + text[:120])


def post_json(url, payload, timeout=60, headers=None, retries=2):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    status, body = fetch(url, data=json.dumps(payload).encode("utf-8"), headers=h,
                         timeout=timeout, method="POST", retries=retries)
    text = body.decode("utf-8", "replace")
    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {"raw": text[:3000]}
    return status, parsed


# ---------------------------------------------------------------- good manners

class NotAllowed(Exception):
    """The site's robots.txt asks automated readers not to fetch this address."""


_robots = {}
_robots_lock = threading.Lock()


# Job-posting APIs that their makers document as public and open to programs without a key.
# robots.txt speaks to page crawlers; for these hosts the published documentation is the permission.
DOCUMENTED_APIS = {"api.smartrecruiters.com"}     # developers.smartrecruiters.com: Posting API, "Without Authentication"


def allowed(url: str) -> bool:
    """Does the site's robots.txt let an automated reader fetch this address? (cached for a day)"""
    u = urlparse(url)
    if (u.hostname or "").lower() in DOCUMENTED_APIS:
        return True
    root = "%s://%s" % (u.scheme, u.netloc)
    with _robots_lock:
        hit = _robots.get(root)
    if hit is None or hit[0] < time.time():
        rule = True                                  # no robots.txt: nothing is forbidden
        ttl = 86400
        try:
            status, body = fetch(root + "/robots.txt", timeout=15, retries=1)
            if status == 200 and b"<html" not in body[:400].lower():
                rule = _parse_robots(body.decode("utf-8", "replace"))
            elif status in (401, 403):
                rule = False                         # the site refuses robots altogether
        except ConnectionError:
            ttl = 600                                # could not ask: try again soon
        hit = (time.time() + ttl, rule)
        with _robots_lock:
            _robots[root] = hit
    rule = hit[1]
    if rule is True or rule is False:
        return rule
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    return _robots_allows(rule, path)


def _parse_robots(text: str) -> list:
    """The rules of robots.txt that apply to this reader: [(allow, pattern)] (RFC 9309).

    The group that names "jobagent" is used if there is one, otherwise the "*" group."""
    groups, agents, rules, in_rules = [], [], [], False
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, value = [x.strip() for x in line.split(":", 1)]
        field = field.lower()
        if field == "user-agent":
            if in_rules:
                groups.append((agents, rules))
                agents, rules, in_rules = [], [], False
            agents.append(value.lower())
        elif field in ("allow", "disallow"):
            in_rules = True
            if agents and value:
                rules.append((field == "allow", value))
    if agents:
        groups.append((agents, rules))
    mine = [r for a, rs in groups if any(x != "*" and x in "jobagent" for x in a) for r in rs]
    if not mine and not any(x != "*" and x in "jobagent" for a, _ in groups for x in a):
        mine = [r for a, rs in groups if "*" in a for r in rs]
    return mine


def _robots_allows(rules: list, path: str) -> bool:
    """The longest matching rule decides; Allow wins a tie; no matching rule means allowed."""
    best_len, best_allow = -1, True
    for allow, pattern in rules:
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in pattern.rstrip("$"))
        if re.match(rx + ("$" if pattern.endswith("$") else ""), path):
            n = len(pattern)
            if n > best_len or (n == best_len and allow):
                best_len, best_allow = n, allow
    return best_allow


def robots_text(url: str) -> str:
    u = urlparse(url)
    try:
        status, body = fetch("%s://%s/robots.txt" % (u.scheme, u.netloc), timeout=15, retries=0)
        return body.decode("utf-8", "replace")[:6000] if status == 200 else "(HTTP %s)" % status
    except ConnectionError as e:
        return "(%s)" % e


def polite_text(url, timeout=30, headers=None, retries=1) -> str:
    if not allowed(url):
        raise NotAllowed("robots.txt does not allow reading %s" % redact(url))
    return get_text(url, timeout, headers, retries)


def polite_json(url, timeout=30, headers=None, retries=1):
    if not allowed(url):
        raise NotAllowed("robots.txt does not allow reading %s" % redact(url))
    return get_json(url, timeout, headers, retries)


def polite_post(url, payload, timeout=40, retries=1):
    if not allowed(url):
        raise NotAllowed("robots.txt does not allow reading %s" % redact(url))
    status, data = post_json(url, payload, timeout=timeout, retries=retries)
    if status != 200:
        raise HttpError(status, url, str(data)[:3000])
    return data


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_short(url: str, hops: int = 3) -> str:
    """Where a short link (short.gy) points, without fetching the destination page itself."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_context()))
    for _ in range(hops):
        if "short.gy" not in (urlparse(url).hostname or ""):
            break
        req = urllib.request.Request(url)
        req.add_header("User-Agent", UA)
        try:
            opener.open(req, timeout=20)
            break
        except urllib.error.HTTPError as e:
            target = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
            if not target:
                break
            url = target
        except Exception:                            # noqa: BLE001
            break
    return url
