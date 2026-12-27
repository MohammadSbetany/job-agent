"""Fake network for tests: job sources, Gemini and Telegram, all in memory."""
import json
import re
import threading
from urllib.parse import urlparse

from jobagent import net


class World:
    def __init__(self):
        self.boards = {}          # url prefix -> json-able object or callable
        self.sent = []            # telegram messages
        self.docs = []
        self.updates = []
        self.ai_calls = []
        self.ai_fail = None       # e.g. 429
        self.offline = False
        self.fail_urls = set()
        self.models = ["gemini-3.1-flash-lite", "gemini-3.8-flash"]
        self.chat = {}            # host -> {"models": [...], "fail": None or status, "calls": [], "analyzer": None, "nojson": False}
        self.analyzer = default_analyzer

    # -- the replacement for net.fetch
    def fetch(self, url, data=None, headers=None, timeout=30, method=None, retries=2):
        if self.offline:
            raise ConnectionError("offline")
        u = urlparse(url)
        if u.hostname == "api.telegram.org":
            return self._telegram(u, data)
        if u.hostname == "generativelanguage.googleapis.com":
            return self._gemini(u, data)
        if u.hostname in self.chat:
            return self._chat(u, data, headers or {})
        for prefix, payload in self.boards.items():
            if url.startswith(prefix):
                if prefix in self.fail_urls:
                    return 500, b"boom"
                body = payload(url) if callable(payload) else payload
                if isinstance(body, (dict, list)):
                    body = json.dumps(body)
                return 200, body.encode("utf-8")
        return 404, b"not found"

    def _telegram(self, u, data):
        method = u.path.rsplit("/", 1)[-1]
        if method == "sendDocument":
            self.docs.append(data)
            return 200, b'{"ok":true,"result":{}}'
        payload = json.loads(data.decode("utf-8")) if data else {}
        if method == "sendMessage":
            self.sent.append(payload)
            return 200, json.dumps({"ok": True, "result": {"message_id": len(self.sent)}}).encode()
        if method == "getUpdates":
            ups, self.updates = self.updates, []
            return 200, json.dumps({"ok": True, "result": ups}).encode()
        if method == "editMessageText":
            self.sent.append({"edit": True, **payload})
        if method == "getMe":
            return 200, b'{"ok":true,"result":{"username":"test_bot"}}'
        return 200, b'{"ok":true,"result":true}'

    def _gemini(self, u, data):
        if u.path.endswith("/models"):
            return 200, json.dumps({"models": [{"name": "models/" + m, "supportedGenerationMethods":
                                                ["generateContent"]} for m in self.models]}).encode()
        if self.ai_fail:
            return self.ai_fail, json.dumps({"error": {"message": "quota"}}).encode()
        payload = json.loads(data.decode("utf-8"))
        system = payload["systemInstruction"]["parts"][0]["text"]
        user = payload["contents"][0]["parts"][-1]["text"]
        self.ai_calls.append(user)
        out = self.analyzer(system, user)
        return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}],
                                "usageMetadata": {"promptTokenCount": 3000, "candidatesTokenCount": 300,
                                                  "thoughtsTokenCount": 100}}).encode()

    def _chat(self, u, data, headers):
        """A provider that speaks the chat-completions format."""
        c = self.chat[u.hostname]
        if not headers.get("Authorization", "").startswith("Bearer "):
            return 401, b'{"error":{"message":"no key"}}'
        if u.path.endswith("/models"):
            return 200, json.dumps({"data": [{"id": m} for m in c["models"]]}).encode()
        if c.get("fail"):
            return c["fail"], json.dumps({"error": {"message": c.get("fail_msg") or "limit or credits"}}).encode()
        payload = json.loads(data.decode("utf-8"))
        if c.get("delay"):                       # a provider that takes a moment, to see postings read side by side
            c["now"] = c.get("now", 0) + 1
            c["peak"] = max(c.get("peak", 0), c["now"])
            threading.Event().wait(c["delay"])     # (some tests switch time.sleep off)
            c["now"] -= 1
        if c.get("nojson") and payload.get("response_format"):
            return 400, json.dumps({"error": {"message": "response_format is not supported"}}).encode()
        system, user = payload["messages"][0]["content"], payload["messages"][1]["content"]
        c.setdefault("calls", []).append(payload["model"])
        out = (c.get("analyzer") or self.analyzer)(system, user)
        return 200, json.dumps({"choices": [{"message": {"content": "```json\n%s\n```" % json.dumps(out)}}],
                                "usage": {"prompt_tokens": 3000, "completion_tokens": 400}}).encode()

    def texts(self):
        return [m.get("text", "") for m in self.sent]


def default_analyzer(system, user):
    """A tiny stand-in for the AI: reads markers out of the job text."""
    if "control channel" in system:
        msg = user.split("USER MESSAGE\n", 1)[1]
        m = re.match(r"add (\w+)", msg, re.I)
        if m:
            return {"intent": "profile_edit", "ops": [{"op": "add_skill", "name": m.group(1), "level": "strong"}], "reply": ""}
        m = re.match(r"remove (\w+)", msg, re.I)
        if m:
            return {"intent": "profile_edit", "ops": [{"op": "remove_skill", "name": m.group(1)}], "reply": ""}
        return {"intent": "other", "ops": [], "reply": "Try /help"}
    if "careers page" in system:
        jobs, more = [], []
        for line in user.split("LINKS\n", 1)[1].splitlines():
            i, text, url = [x.strip() for x in line.split(" | ", 2)]
            if re.search(r"engineer|developer|מפתח", text, re.I):
                jobs.append({"link": int(i), "title": text.split(" · ")[0], "location": "Tel Aviv" if "Tel Aviv" in text else ""})
            elif "All positions" in text:
                more.append(int(i))
        if "INLINEJOB" in user:
            jobs.append({"link": None, "title": "Inline QA Engineer", "location": ""})
        return {"jobs": jobs, "more": more}
    if "turn a CV" in system:
        return {"name": "Mohammad Sbetany", "headline": "x", "degree": {"level": "bachelor", "field": "Software Engineering", "completed": True},
                "industry_years": 0, "experience": [], "skills": {"strong": ["React", "Python", "Kubernetes"], "working": ["Java"], "learning": []},
                "areas": [], "projects": ["p1"], "languages": {"Arabic": "native"}, "location": "Israel", "notes": []}
    if "JOB POSTING" not in user:
        return {"ok": True}
    profile, job = user.split("JOB POSTING", 1)
    def has(skill):
        return re.search(r"(?<![\w])%s(?![\w])" % re.escape(skill), profile, re.I) is not None
    must = []
    m = re.search(r"MUST:([^\n]*?)(?=\s+YEARS:|\s+no years|\s*$)", job, re.M)
    if m:
        for s in [x.strip() for x in m.group(1).split(",") if x.strip()]:
            must.append({"req": s, "status": "have" if has(s) else "missing"})
    ym = re.search(r"YEARS:(\d+)", job)
    software = "NOTSOFTWARE" not in job
    return {
        "title": (re.search(r"Title: (.*)", job) or [None, ""])[1], "company": "",
        "is_software_role": software, "role_area": "backend" if software else "not_tech",
        "min_years": int(ym.group(1)) if ym else None, "years_evidence": ym.group(0) if ym else "",
        "entry_level": "ENTRY" in job, "seniority": "senior" if "SENIORROLE" in job else "unknown",
        "requires_enrolled_student": "STUDENTONLY" in job, "must_have": must, "nice_to_have": [],
        "degree": {"required": "master" if "MSC" in job else "bachelor", "status": "missing" if "MSC" in job else "have"},
        "languages": [], "work_location": "abroad" if "ABROAD" in job else ("remote" if "REMOTEJOB" in job else "israel"),
        "israel_eligible": "no" if "USONLY" in job else ("unclear" if "REMOTEJOB" in job else "yes"),
        "location_note": "US only" if "USONLY" in job else "", "security_clearance": "CLEARANCE" in job,
        "summary": "A test role.",
    }


def install(world):
    net.fetch = world.fetch
