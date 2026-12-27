"""End-to-end tests with a fake network. Run:  python3 -m unittest discover -s tests -v"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_tmp = tempfile.mkdtemp(prefix="jobagent-test-")
os.environ["JOBAGENT_STATE"] = _tmp
os.environ["TELEGRAM_BOT_TOKEN"] = "123:TESTTOKEN"
os.environ["GEMINI_API_KEY"] = "TESTKEY"

from pathlib import Path  # noqa: E402

from jobagent import ai, bot, config, match, notify, profile, scan, service, sources, store, telegram  # noqa: E402
from jobagent import text as T  # noqa: E402
import fake  # noqa: E402

NOW_ISO = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
OLD_ISO = "2026-03-12T09:18:15.658+00:00"


def gh_job(i, title, loc, body, dept="R&D", published=OLD_ISO):
    # same shape as boards-api.greenhouse.io (content is HTML-escaped HTML)
    return {"absolute_url": "https://example.com/job/%d" % i, "id": i, "title": title, "updated_at": published,
            "first_published": published, "location": {"name": loc}, "company_name": "Acme",
            "content": "&lt;p&gt;%s&lt;/p&gt;" % body, "departments": [{"id": 1, "name": dept}],
            "offices": [{"id": 2, "name": loc, "location": None}]}


def lever_job(i, title, loc, plain, reqs, country="IL", wt="hybrid", created=1795350357006):
    return {"id": "lv-%d" % i, "text": title, "categories": {"location": loc, "allLocations": [loc],
            "department": "R&D", "team": "Algo", "commitment": "Full time"}, "country": country,
            "workplaceType": wt, "createdAt": created, "descriptionPlain": plain,
            "lists": [{"text": "All you need is:", "content": "<li>%s</li>" % reqs}], "additionalPlain": "",
            "hostedUrl": "https://jobs.eu.lever.co/mobi/lv-%d" % i}


def ashby_job(i, title, loc, plain, country="Israel", remote=None, wt=None):
    return {"id": "ab-%d" % i, "title": title, "department": "Eng", "team": "Core", "location": loc,
            "secondaryLocations": [], "publishedAt": OLD_ISO, "isListed": True, "isRemote": remote,
            "workplaceType": wt, "address": {"postalAddress": {"addressCountry": country, "addressLocality": loc}},
            "jobUrl": "https://jobs.ashbyhq.com/wonder/ab-%d" % i, "descriptionPlain": plain}


def comeet_job(i, title, body, level="Junior", city="Jerusalem"):
    return {"uid": "53.E%02d" % i, "name": title, "department": "R&D", "experience_level": level,
            "workplace_type": "Hybrid", "is_internal": False, "time_updated": "2026-12-20T11:02:26Z",
            "location": {"name": "%s Office" % city, "city": city, "country": "IL", "is_remote": False},
            "url_active_page": "https://www.comeet.com/jobs/cross/C7.00F/x/53.E%02d" % i,
            "details": [{"name": "Description", "order": 1, "value": "<p>About us</p>"},
                        {"name": "Requirements", "order": 2, "value": "<ul><li>%s</li></ul>" % body},
                        {"name": "Privacy", "order": 9, "value": None}]}


POLAK = {"updatedAt": "2026-12-09", "companies": [
    {"name": "Acme", "careersUrl": "https://polak.short.gy/jobs-acme", "sourceUrl": "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=false"},
    {"name": "Mobi", "careersUrl": "https://polak.short.gy/jobs-mobi", "sourceUrl": "https://jobs.eu.lever.co/mobi"},
    {"name": "Wonder", "careersUrl": "https://polak.short.gy/jobs-wonder", "sourceUrl": "https://api.ashbyhq.com/posting-api/job-board/wonder?includeCompensation=true"},
    {"name": "Cross", "careersUrl": "https://polak.short.gy/jobs-cross", "sourceUrl": "https://www.comeet.co/careers-api/2.0/company/C7.00F/positions?token=ABCDEF1234567890&details=true"},
    {"name": "PageCo", "careersUrl": "https://polak.short.gy/jobs-pageco", "sourceUrl": "https://www.comeet.com/jobs/pageco/17.008"},
    {"name": "Rafael", "careersUrl": "https://polak.short.gy/jobs-rafael", "sourceUrl": "https://career.rafael.co.il/search/"},
    {"name": "Akamai (אקמאי)", "careersUrl": "https://polak.short.gy/jobs-akamai", "sourceUrl": "https://jobs.akamai.com/en/sites/CX_1/jobs?location=Israel"},
    {"name": "Akamai Technologies", "careersUrl": "https://polak.short.gy/jobs-akamai-technologies", "sourceUrl": "https://jobs.akamai.com/en/sites/CX_1/jobs?location=Israel&mode=location"},
]}


def make_world():
    w = fake.World()
    w.boards["https://www.shaharpolak.com/api/hiring.json"] = POLAK
    w.acme = [
        gh_job(1, "Junior Backend Developer", "Tel Aviv, Israel", "ENTRY MUST:Python,FastAPI,Docker YEARS:0"),
        gh_job(2, "Software Engineer", "Tel Aviv, Israel", "We need 2 years of experience. YEARS:2 MUST:React,TypeScript,Kubernetes"),
        gh_job(3, "Senior Backend Engineer", "Tel Aviv, Israel", "5+ years of experience in backend development"),
        gh_job(4, "Account Executive", "Tel Aviv, Israel", "Sell things", dept="Sales"),
        gh_job(5, "Software Engineer", "Sunnyvale", "MUST:Python YEARS:0"),
        gh_job(6, "Solutions Engineer", "Haifa, Israel", "MUST:Go,Rust,Scala,Kafka YEARS:1"),
        gh_job(7, "Backend Engineer", "Herzliya, Israel", "MUST:Python,Docker no years stated here"),
        gh_job(8, "Process Engineer", "Kiryat Gat, Israel", "NOTSOFTWARE chemical process"),
        gh_job(9, "Algorithm Developer", "Haifa, Israel", "MSC MUST:Python YEARS:0"),
        gh_job(10, "Full Stack Developer", "Jerusalem, Israel", "CLEARANCE ENTRY MUST:React,Node.js YEARS:1"),
    ]
    w.boards["https://boards-api.greenhouse.io/v1/boards/acme/jobs"] = lambda url: {"jobs": w.acme, "meta": {"total": len(w.acme)}}
    w.boards["https://api.eu.lever.co/v0/postings/mobi"] = [
        lever_job(1, "3D Deep Learning Algorithm Developer", "Jerusalem, Israel", "We research lidar.",
                  "3+ years of experience in developing Deep Learning algorithms"),
        lever_job(2, "Student Software Developer", "Jerusalem, Israel", "STUDENTONLY MUST:C++ YEARS:0", "C++"),
    ]
    w.boards["https://api.ashbyhq.com/posting-api/job-board/wonder"] = {"apiVersion": "1", "jobs": [
        ashby_job(1, "Forward Deployed Engineer", "Sofia", "MUST:Python YEARS:0", country="Bulgaria"),
        ashby_job(2, "AI Engineer", "Tel Aviv", "ENTRY MUST:Python,LLM API integration,Docker YEARS:1"),
    ]}
    w.boards["https://www.comeet.co/careers-api/2.0/company/C7.00F/positions"] = [
        comeet_job(1, "מפתח/ת Full Stack", "ניסיון של 4 שנים בפיתוח", level="Senior"),
        comeet_job(2, "مطور برمجيات مبتدئ", "خبرة سنة واحدة ENTRY MUST:JavaScript,React YEARS:1"),
    ]
    w.boards["https://www.comeet.com/jobs/pageco/17.008"] = (
        '<html><script>\n  COMPANY_DATA = {"name": "PageCo", "company_uid": "17.008", "token": "TOKEN1234567890AB"};\n</script></html>')
    w.boards["https://www.comeet.co/careers-api/2.0/company/17.008/positions"] = [
        comeet_job(3, "QA Automation Engineer", "ENTRY MUST:Python,pytest YEARS:0", city="Haifa")]
    for b in ("nanit", "yotpo", "cymulate", "via", "lightrun"):
        w.boards["https://boards-api.greenhouse.io/v1/boards/%s/jobs" % b] = {"jobs": []}
    w.boards["https://api.ashbyhq.com/posting-api/job-board/Snyk"] = {"jobs": []}
    w.boards["https://api.lever.co/v0/postings/walkme"] = []
    w.boards["https://himalayas.app/jobs/api/search"] = lambda url: {"jobs": [] if "page=2" in url or "page=3" in url else [
        {"title": "Junior Python Developer", "companyName": "RemoteCo", "locationRestrictions": [], "seniority": ["Entry-level"],
         "categories": ["Backend"], "description": "<p>REMOTEJOB ENTRY MUST:Python YEARS:0</p>", "pubDate": int(time.time()) - 3600,
         "applicationLink": "https://himalayas.app/companies/remoteco/jobs/jr?utm_source=api",
         "guid": "https://himalayas.app/companies/remoteco/jobs/jr"},
        {"title": "Customer Success Manager", "companyName": "X", "locationRestrictions": ["Israel"], "seniority": ["Mid-level"],
         "categories": [], "description": "x", "pubDate": 1, "applicationLink": "https://himalayas.app/a", "guid": "https://himalayas.app/a"},
    ]}
    fake.install(w)
    return w


def reset_state():
    store.close()
    for f in Path(_tmp).glob("jobs.db*"):
        f.unlink()
    for f in Path(_tmp).glob("settings.json"):
        f.unlink()
    config.save_setting("directory_enabled", False)
    config.save_setting("ai_rpm", 10000)
    ai._recent.clear()
    ai.EXTRA_BUDGET = 0
    service.init_state()
    store.kv_set("chat_id", 777)


def say(text=None, document=None, chat=777):
    msg = {"chat": {"id": chat, "type": "private"}}
    if text is not None:
        msg["text"] = text
    if document:
        msg["document"] = document
    bot.handle_update({"update_id": 1, "message": msg})


def press(world, yes=True):
    """Press the Yes/No button of the last message that has buttons."""
    for m in reversed(world.sent):
        if m.get("reply_markup"):
            data = m["reply_markup"]["inline_keyboard"][0][0 if yes else 1]["callback_data"]
            bot.handle_update({"update_id": 2, "callback_query": {"id": "cb", "data": data,
                               "message": {"message_id": 5, "chat": {"id": 777}}}})
            return
    raise AssertionError("no message with buttons")


class RulesTest(unittest.TestCase):
    def test_years_three_languages(self):
        self.assertEqual(T.rule_min_years("At least 3 years of experience with Python"), 3)
        self.assertEqual(T.rule_min_years("2-4 years of experience"), 2)
        self.assertEqual(T.rule_min_years("ניסיון של 3 שנים בפיתוח"), 3)
        self.assertEqual(T.rule_min_years("לפחות שנתיים ניסיון"), 2)
        self.assertEqual(T.rule_min_years("خبرة لا تقل عن ٥ سنوات"), 5)
        self.assertEqual(T.rule_min_years("خبرة سنتين في البرمجة"), 2)
        self.assertIsNone(T.rule_min_years("Our company has 20 years of experience in the market"))
        self.assertIsNone(T.rule_min_years("A great team, no experience needed"))
        self.assertEqual(T.rule_min_years("5+ years required. Advantage: 1 year of experience with Go"), 1)
        self.assertEqual(T.rule_min_years("Data Engineer\nWe need 4+ years of experience with Python"), 4)
        self.assertIsNone(T.rule_min_years("We have 15 years of experience building products"))

    def test_location(self):
        self.assertEqual(T.classify_location("Tel Aviv/ Netanya, Israel"), "israel")
        self.assertEqual(T.classify_location("Jerusalem Office", "IL"), "israel")
        self.assertEqual(T.classify_location("משרדי החברה בתל אביב"), "israel")
        self.assertEqual(T.classify_location("القدس"), "israel")
        self.assertEqual(T.classify_location("Remote, US"), "remote_restricted")
        self.assertEqual(T.classify_location("Remote"), "remote")
        self.assertEqual(T.classify_location("Remote - EMEA"), "remote")
        self.assertEqual(T.classify_location("Chicago, IL"), "abroad")
        self.assertEqual(T.classify_location(""), "unknown")

    def test_titles(self):
        self.assertEqual(T.title_class("Account Executive"), "nontech")
        self.assertEqual(T.title_class("מפתח/ת Full Stack"), "tech")
        self.assertEqual(T.title_class("مطور برمجيات"), "tech")
        self.assertEqual(T.title_class("Solutions Engineer"), "tech")
        self.assertEqual(T.title_class("Growth Wizard"), "other")
        self.assertTrue(T.senior_title("Senior Backend Engineer"))
        self.assertFalse(T.senior_title("Junior Developer"))

    def test_decide(self):
        cfg = config.settings()
        base = {"is_software_role": True, "work_location": "israel", "israel_eligible": "yes", "seniority": "unknown",
                "degree": {"required": "bachelor", "status": "have"}, "languages": []}
        skills = lambda h, m: [{"req": "h%d" % i, "status": "have"} for i in range(h)] + [{"req": "m%d" % i, "status": "missing"} for i in range(m)]
        d = match.decide(dict(base, min_years=1, must_have=skills(8, 1)), cfg)
        self.assertEqual(d["tier"], "strong")
        d = match.decide(dict(base, min_years=1, must_have=skills(6, 4)), cfg)
        self.assertEqual(d["tier"], "try")
        d = match.decide(dict(base, min_years=1, must_have=skills(2, 8)), cfg)
        self.assertEqual(d["tier"], "rejected")
        d = match.decide(dict(base, min_years=2, must_have=skills(7, 3)), cfg)
        self.assertEqual(d["tier"], "try")              # 2 years + good fit: the gap is small
        d = match.decide(dict(base, min_years=2, must_have=skills(5, 5)), cfg)
        self.assertEqual(d["tier"], "rejected")         # gaps add up
        d = match.decide(dict(base, min_years=3, must_have=skills(9, 0)), cfg)
        self.assertEqual(d["tier"], "rejected")
        self.assertIn("3+ years", d["reason"])
        d = match.decide(dict(base, min_years=None, must_have=skills(4, 1)), cfg)
        self.assertEqual(d["tier"], "unclear")
        d = match.decide(dict(base, min_years=None, entry_level=True, must_have=skills(5, 0)), cfg)
        self.assertEqual(d["tier"], "strong")           # "junior" with no number counts as 0 years
        d = match.decide(dict(base, min_years=None, seniority="senior", must_have=skills(5, 0)), cfg)
        self.assertEqual(d["tier"], "rejected")
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), security_clearance=True), cfg)
        self.assertEqual(d["tier"], "strong")           # clearance is a warning, not a rejection
        self.assertIn("needs a security clearance", d["flags"])
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), work_location="remote", israel_eligible="no"), cfg)
        self.assertEqual(d["tier"], "rejected")
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), work_location="remote", israel_eligible="unclear"), cfg)
        self.assertEqual(d["tier"], "try")              # never "strong" until remote clearly includes Israel
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), work_location="remote", israel_eligible="unclear"), cfg, israel_ok=True)
        self.assertEqual(d["tier"], "strong")
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), languages=[{"lang": "English", "level": "fluent", "status": "partial"}]), cfg)
        self.assertEqual(d["tier"], "strong")
        self.assertTrue(any("English" in f for f in d["flags"]))
        d = match.decide(dict(base, min_years=0, must_have=skills(5, 0), languages=[{"lang": "German", "status": "missing"}]), cfg)
        self.assertEqual(d["tier"], "rejected")
        d = match.decide(dict(base, is_software_role=False), cfg)
        self.assertEqual(d["tier"], "irrelevant")

    def test_detect(self):
        d = sources.detect
        self.assertEqual(d("https://boards.greenhouse.io/wizinc")["board"], "wizinc")
        self.assertEqual(d("https://job-boards.eu.greenhouse.io/eonio")["ats"], "greenhouse")
        self.assertEqual(d("https://boards-api.greenhouse.io/v1/boards/jfrog/jobs?content=true")["board"], "jfrog")
        self.assertEqual(d("https://jobs.eu.lever.co/mobileye"), {"ats": "lever", "board": "mobileye", "region": "eu", "extra": {}})
        self.assertEqual(d("https://api.lever.co/v0/postings/CYE?mode=json")["board"], "CYE")
        self.assertEqual(d("https://api.ashbyhq.com/posting-api/job-board/monday.com")["board"], "monday.com")
        c = d("https://www.comeet.com/jobs/cyera/17.008")
        self.assertEqual((c["ats"], c["extra"]["slug"], c["extra"]["uid"]), ("comeet", "cyera", "17.008"))
        c = d("https://www.comeet.co/careers-api/2.0/company/C7.00F/positions?token=ABC123&details=true")
        self.assertEqual(c["extra"]["token"], "ABC123")
        self.assertIsNone(d("https://career.rafael.co.il/search/"))
        self.assertIsNone(d("https://www.linkedin.com/jobs/view/1"))

    def test_split(self):
        parts = telegram.split("\n".join("line %d %s" % (i, "x" * 80) for i in range(200)), 1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts) and len(parts) > 10)


class FlowTest(unittest.TestCase):
    def setUp(self):
        reset_state()
        self.w = make_world()

    def test_full_flow(self):
        w = self.w
        stats = scan.import_company_list(force=True)
        c = notify.company_counts()
        self.assertEqual(c["new"], 5 + 7)               # 5 readable from the list + 7 extras
        self.assertEqual(c["unsupported"], 2)           # Rafael + Akamai (listed twice, stored once)
        self.assertIsNotNone(stats)
        # tokens must never be shown
        for r in store.companies():
            self.assertNotIn("token=ABCDEF", r["url"] or "")

        out = scan.run_scan()
        self.assertEqual(out["companies"]["failed"], 0, out)
        jobs = {r["title"] + "|" + (r["location"] or ""): r for r in store.db().execute("SELECT * FROM jobs")}
        get = lambda t: next(v for k, v in jobs.items() if k.startswith(t))
        self.assertEqual(get("Junior Backend Developer")["tier"], "strong")
        self.assertEqual(get("Software Engineer|Tel Aviv")["tier"], "try")           # 2 years, 2 of 3 skills
        self.assertEqual(get("Senior Backend Engineer")["decided_by"], "rule")       # 5+ years: no AI call spent
        self.assertEqual(get("Senior Backend Engineer")["tier"], "rejected")
        self.assertEqual(get("Account Executive")["skip_reason"], "not software")
        self.assertEqual(get("Software Engineer|Sunnyvale")["skip_reason"], "outside Israel")
        self.assertEqual(get("Solutions Engineer")["tier"], "rejected")              # 1 year but no matching skills
        self.assertEqual(get("Backend Engineer|Herzliya")["tier"], "unclear")        # years not stated
        self.assertEqual(get("Process Engineer")["tier"], "irrelevant")
        self.assertEqual(get("Algorithm Developer")["tier"], "rejected")             # needs MSc
        self.assertEqual(get("Full Stack Developer")["tier"], "strong")              # clearance = warning only
        self.assertEqual(get("3D Deep Learning")["decided_by"], "rule")              # Lever list text is read
        self.assertEqual(get("Student Software Developer")["tier"], "rejected")      # he has graduated
        self.assertEqual(get("Forward Deployed Engineer")["skip_reason"], "outside Israel")
        self.assertEqual(get("AI Engineer")["tier"], "strong")
        self.assertEqual(get("מפתח/ת Full Stack")["decided_by"], "rule")             # Hebrew: 4 years
        self.assertEqual(get("مطور برمجيات مبتدئ")["tier"], "strong")                # Arabic junior job
        self.assertEqual(get("QA Automation Engineer")["tier"], "strong")            # Comeet token read from page
        self.assertEqual(get("Junior Python Developer")["tier"], "strong")           # Himalayas, open to Israel
        self.assertEqual(get("Customer Success Manager")["skip_reason"], "not software")

        # strong matches that were already open arrive grouped; the fresh Himalayas one arrives on its own
        texts = w.texts()
        grouped = [t for t in texts if "Already-open jobs" in t]
        self.assertTrue(grouped)
        self.assertTrue(any("New job for you" in t and "Junior Python Developer" in t for t in texts))
        joined = "\n".join(texts)
        for title in ("Junior Backend Developer", "AI Engineer", "مطور برمجيات مبتدئ", "QA Automation Engineer"):
            self.assertIn(title, joined)
        self.assertIn("needs a security clearance", joined)
        self.assertIn("📅 Posted 12 Mar 2026 ·", joined)             # Greenhouse/Ashby give the posting date
        self.assertIn("📅 Updated 20 Dec 2026 · 7 days ago" if time.strftime("%Y-%m-%d") == "2026-12-27" else "📅 Updated 20 Dec 2026", joined)   # Comeet: last update only
        self.assertIn("📅 Posted %s · today" % time.strftime("%d %b %Y"), joined)   # Himalayas job from an hour ago
        self.assertIn("himalayas.app/companies/remoteco/jobs/jr?utm_source=api", joined)   # their link, unchanged
        self.assertNotIn("TESTTOKEN", joined)

        # a second scan finds nothing new and sends nothing
        n_sent, n_ai = len(w.sent), len(w.ai_calls)
        scan.run_scan()
        self.assertEqual((len(w.sent), len(w.ai_calls)), (n_sent, n_ai))

        # a new strong job appears: immediate alert of its own
        w.acme.append(gh_job(11, "Graduate Software Engineer", "Tel Aviv, Israel", "ENTRY MUST:Python,React YEARS:0", published=NOW_ISO))
        scan.run_scan()
        self.assertEqual(len(w.sent), n_sent + 1)
        self.assertIn("New job for you", w.sent[-1]["text"])
        self.assertIn("Graduate Software Engineer", w.sent[-1]["text"])

        # daily summary: every tier, rejected with reasons, then nothing is repeated
        w.sent.clear()
        notify.send_summary()
        s = w.sent[0]["text"]
        self.assertIn("📅 posted 12 Mar", s)
        self.assertIn("📅 updated 20 Dec", s)
        for needle in ("Daily summary", "Strong matches", "Worth a try", "Years not stated", "Rejected",
                       "asks for 5+ years", "requires a master's degree", "for current students only",
                       "Skipped without reading", "outside Israel", "docs.indeed.com" if "All your job-search" in s else "/links"):
            self.assertIn(needle, s)
        w.sent.clear()
        notify.send_summary()
        self.assertIn("No new software jobs", w.sent[0]["text"])

    def test_profile_edit_rescore_and_undo(self):
        w = self.w
        scan.import_company_list(force=True)
        scan.run_scan()
        row = store.db().execute("SELECT * FROM jobs WHERE title='Software Engineer' AND tier='try'").fetchone()
        self.assertIsNotNone(row)                        # missing Kubernetes
        w.sent.clear()
        say("add Kubernetes, I used it in my project")
        self.assertIn("Add skill: Kubernetes", w.sent[-1]["text"])
        self.assertNotIn("Kubernetes", profile.all_skills(profile.current()))   # nothing saved before "Yes"
        press(w, yes=True)
        self.assertIn("Kubernetes", profile.current()["skills"]["strong"])
        self.assertTrue(bot.scan_now.is_set())
        scan.score_pending(config.settings())
        row = store.job(row["uid"])
        self.assertEqual(json.loads(row["analysis"])["decision"]["missing"], [])
        # /undo
        say("/undo")
        self.assertNotIn("Kubernetes", profile.all_skills(profile.current()))
        # declining changes nothing
        say("remove Python")
        press(w, yes=False)
        self.assertIn("Python", profile.all_skills(profile.current()))

    def test_bot_commands(self):
        w = self.w
        scan.import_company_list(force=True)
        say("/help"); self.assertIn("Paste a job description", w.sent[-1]["text"])
        say("/links")
        for needle in ("docs.indeed.com/mcp", "linkedin.com", "glassdoor.com", "hiremetech.com", "startup.jobs",
                       "Paste a job here", "himalayas.app", "shaharpolak.com"):
            self.assertIn(needle, w.sent[-1]["text"])
        say("/todo"); self.assertIn("Rafael", w.sent[-1]["text"])
        for spelling in ("/not_included", "/job-list-not-included", "/job_list_not_included"):
            say(spelling)
            for needle in ("Rafael", "Still being connected", "linkedin.com", "glassdoor.com", "Companies (0)"):
                self.assertIn(needle, w.sent[-1]["text"])
            self.assertNotIn("jobs-rafael", w.sent[-1]["text"])      # no link until every way has been tried
        say("/profile"); self.assertIn("Strong skills", w.sent[-1]["text"])
        self.assertNotIn("@", w.sent[-1]["text"].replace("@BotFather", ""))      # no email in the profile
        say("/companies"); self.assertIn("not connected yet", w.sent[-1]["text"])
        say("/companies raf"); self.assertIn("Rafael", w.sent[-1]["text"])
        say("/status"); self.assertIn("Last scan", w.sent[-1]["text"])
        say("/cv"); self.assertEqual(len(w.docs), 1)
        # messages from anyone else are ignored
        n = len(w.sent)
        say("/profile", chat=999)
        self.assertEqual(len(w.sent), n)

        # /add: supported link, own-site link that embeds a job system, and an unreadable site
        w.boards["https://boards-api.greenhouse.io/v1/boards/newco/jobs"] = {"jobs": [gh_job(50, "Junior Developer", "Haifa, Israel", "ENTRY MUST:Python YEARS:0")]}
        say("/add https://job-boards.greenhouse.io/newco NewCo")
        self.assertIn("Now watching <b>NewCo</b>", w.sent[-1]["text"])
        w.boards["https://ownsite.example/careers"] = '<a href="https://jobs.lever.co/ownsite/abc">Jobs</a>'
        w.boards["https://api.lever.co/v0/postings/ownsite"] = []
        say("/add https://ownsite.example/careers")
        self.assertIn("found its job system", w.sent[-1]["text"])
        say("/add https://nothing.example/jobs Mystery")
        self.assertIn("/todo", w.sent[-1]["text"])
        say("/add https://job-boards.greenhouse.io/newco")
        self.assertIn("already watch", w.sent[-1]["text"])
        # /remove asks first
        say("/remove NewCo"); press(w, yes=True)
        self.assertEqual(store.companies("name='NewCo'")[0]["status"], "removed")
        scan.import_company_list(force=True)             # a list refresh must not bring a removed company back
        say("/remove Acme"); press(w, yes=True)
        scan.import_company_list(force=True)
        self.assertEqual(store.companies("name='Acme'")[0]["status"], "removed")

    def test_pasted_job_and_cv_upload(self):
        w = self.w
        say("Junior Developer at SomeCo\n" + "We are hiring. " * 30 + "\nENTRY MUST:Python,React YEARS:0")
        self.assertIn("Strong match", w.sent[-1]["text"])
        self.assertIn("Apply.", w.sent[-1]["text"])
        say("Backend role\n" + "Great team. " * 40 + "\nYEARS:6 MUST:Python")
        self.assertIn("Rejected", w.sent[-1]["text"])
        say("https://www.linkedin.com/jobs/view/123")
        self.assertIn("paste the job's text", w.sent[-1]["text"])
        # pasted jobs are not repeated in the summary
        w.sent.clear(); notify.send_summary()
        self.assertNotIn("SomeCo", w.sent[0]["text"])
        # CV upload shows a diff and waits for Save
        w.boards["https://api.telegram.org/file/"] = "%PDF-fake"
        orig = telegram.call
        telegram.call = lambda m, p=None, **k: {"file_path": "x.pdf", "file_size": 10} if m == "getFile" else orig(m, p, **k)
        try:
            say(document={"file_id": "F1", "file_name": "New CV.pdf", "mime_type": "application/pdf"})
        finally:
            telegram.call = orig
        self.assertIn("Added skills: Kubernetes", w.sent[-1]["text"])
        self.assertNotIn("Kubernetes", profile.all_skills(profile.current()))
        press(w, yes=True)
        self.assertIn("Kubernetes", profile.all_skills(profile.current()))
        self.assertTrue((config.CV_DIR / "New CV.pdf").exists())

    def test_failures_and_limits(self):
        w = self.w
        scan.import_company_list(force=True)
        scan.run_scan()
        w.sent.clear()
        # one company breaks: alert once after 4 failed scans, then silence, then recovery
        w.fail_urls.add("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
        for _ in range(3):
            scan.run_scan()
        self.assertFalse([t for t in w.texts() if "cannot be read" in t])
        scan.run_scan()
        self.assertEqual(len([t for t in w.texts() if "cannot be read" in t and "Acme" in t]), 1)
        scan.run_scan()
        self.assertEqual(len([t for t in w.texts() if "cannot be read" in t]), 1)
        w.fail_urls.clear()
        scan.run_scan()
        self.assertEqual(store.companies("name='Acme'")[0]["status"], "ok")
        # the computer goes offline: nothing is blamed, nothing is sent
        w.offline = True
        out = scan.run_scan()
        self.assertTrue(out["companies"]["offline"])
        self.assertEqual(notify.company_counts()["failing"], 0)
        w.offline = False
        # AI rate limit: jobs wait, then get read later
        w.acme.append(gh_job(60, "Junior Data Engineer", "Tel Aviv, Israel", "ENTRY MUST:Python,SQL YEARS:0", published=NOW_ISO))
        w.ai_fail = 429
        import jobagent.ai as ai_mod
        real_sleep, ai_mod.time.sleep = ai_mod.time.sleep, lambda s: None
        try:
            out = scan.run_scan()
        finally:
            ai_mod.time.sleep = real_sleep
        self.assertIn("rate limit", out["scoring"]["stopped"])
        self.assertEqual(scan.pending_count(), 1)
        w.ai_fail = None
        store.kv_set("ai_pause_until", 0)
        store.kv_set("ai_rest:gemini", None)
        scan.run_scan()
        self.assertEqual(scan.pending_count(), 0)
        self.assertIn("Junior Data Engineer", w.texts()[-1])
        # prepaid credits at Google used up: jobs wait (they are not marked as failed) and one message is sent
        w.acme.append(gh_job(64, "Junior Platform Developer", "Tel Aviv, Israel", "ENTRY MUST:Go YEARS:0", published=NOW_ISO))
        w.ai_fail = 402
        w.sent.clear()
        out = scan.run_scan()
        self.assertIn("credits are used up", out["scoring"]["stopped"])
        self.assertEqual(scan.pending_count(), 1)
        self.assertEqual(store.db().execute("SELECT count(*) FROM jobs WHERE state='error'").fetchone()[0], 0)
        self.assertTrue(any("Google credits are used up" in t for t in w.texts()))
        w.ai_fail = None
        store.kv_set("ai_pause_until", 0)
        store.kv_set("ai_rest:gemini", None)
        scan.run_scan()
        self.assertEqual(scan.pending_count(), 0)
        # daily AI budget
        config.save_setting("ai_daily_limit", ai.calls_today())
        w.acme.append(gh_job(61, "Junior Web Developer", "Tel Aviv, Israel", "ENTRY MUST:React YEARS:0", published=NOW_ISO))
        out = scan.run_scan()
        self.assertIn("daily AI limit reached", out["scoring"]["stopped"])
        w.sent.clear(); notify.send_summary()
        self.assertIn("still waiting to be read", w.sent[0]["text"])
        # the daily budget in dollars: each call is counted from its tokens (3,000 in, 400 out = $0.00135)
        config.save_setting("ai_daily_limit", 1000000)
        config.save_setting("ai_prices", {"gemini": [0.25, 1.50]})          # as if Google were on its paid tier
        store.kv_set("ai_microusd:" + date.today().isoformat(), 0)
        w.sent.clear()
        scan.run_scan()                                       # the waiting job is read now
        self.assertEqual(scan.pending_count(), 0)
        self.assertAlmostEqual(ai.spent_today(), 0.00135, places=4)
        config.save_setting("ai_daily_usd", 0.002)
        w.acme.append(gh_job(62, "Junior Backend Developer", "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
        w.acme.append(gh_job(63, "Junior QA Automation Engineer", "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
        out = scan.run_scan()                                 # one more call fits, then the budget is used up
        self.assertIn("AI budget is used up", out["scoring"]["stopped"])
        self.assertEqual(scan.pending_count(), 1)
        self.assertTrue(any("AI budget is used up" in t for t in w.texts()))
        n = len(w.ai_calls)
        scan.run_scan()
        self.assertEqual(len(w.ai_calls), n)                  # nothing more is spent today
        say("/status")
        self.assertIn("daily budget", w.sent[-1]["text"])

    def test_directory_sweep(self):
        w = self.w
        config.save_setting("directory_enabled", True)
        config.save_setting("directory_boards_per_scan", 3)
        con = store.db()
        for key, ats, board in (("greenhouse:dirco:", "greenhouse", "dirco"), ("lever:levco:", "lever", "levco")):
            con.execute("INSERT INTO dir_boards(key,ats,board,region,name) VALUES(?,?,?,?,?)", (key, ats, board, "", board.title()))
        listing = [dict(gh_job(1, "Junior Software Engineer", "Tel Aviv, Israel", "", published=NOW_ISO), content=None),
                   dict(gh_job(2, "Software Engineer", "Remote, US", "", published=NOW_ISO), content=None),
                   dict(gh_job(3, "Senior Software Engineer", "Remote", "", published=NOW_ISO), content=None),
                   dict(gh_job(4, "Software Engineer", "Remote", "", published=OLD_ISO), content=None),
                   dict(gh_job(5, "Backend Developer", "Remote", "", published=NOW_ISO), content=None)]
        bodies = {"1": "ENTRY MUST:Python YEARS:0", "5": "REMOTEJOB USONLY MUST:Python YEARS:0"}
        w.boards["https://boards-api.greenhouse.io/v1/boards/dirco/jobs/"] = lambda url: {"content": bodies[url.rsplit("/", 1)[1]]}
        w.boards["https://boards-api.greenhouse.io/v1/boards/dirco/jobs"] = {"jobs": listing}
        w.boards["https://api.lever.co/v0/postings/levco"] = [lever_job(9, "Junior Developer", "Remote", "REMOTEJOB ENTRY MUST:Python YEARS:0", "x", country="", wt="remote", created=int(time.time() * 1000))]
        store.kv_set("company_list_at", store.now())      # skip the company import here
        out = scan.run_scan()
        self.assertEqual(out["directory"]["boards"], 2)
        rows = {r["title"]: r for r in con.execute("SELECT * FROM jobs WHERE kind='directory'")}
        self.assertEqual(set(rows), {"Junior Software Engineer", "Backend Developer", "Junior Developer"})
        self.assertEqual(rows["Junior Software Engineer"]["tier"], "strong")
        self.assertEqual(rows["Backend Developer"]["tier"], "rejected")              # remote, but US only
        self.assertEqual(rows["Junior Developer"]["tier"], "try")                    # remote, Israel not confirmed
        self.assertIn("check that remote includes Israel", rows["Junior Developer"]["analysis"])

    def test_scheduler_helpers(self):
        from datetime import datetime
        store.kv_set("last_summary_date", None)
        self.assertFalse(service.summary_due(datetime(2026, 12, 27, 12, 29)))
        self.assertTrue(service.summary_due(datetime(2026, 12, 27, 12, 30)))
        self.assertTrue(service.summary_due(datetime(2026, 12, 27, 18, 5)))          # computer was asleep at 12:30
        store.kv_set("last_summary_date", "2026-12-27")
        self.assertFalse(service.summary_due(datetime(2026, 12, 27, 18, 5)))
        xml = service.plist_xml(keep_awake=False)
        self.assertIn("<string>run</string>", xml)
        self.assertIn("KeepAlive", xml)



class MigrationTest(unittest.TestCase):
    def test_old_database_gets_the_date_column(self):
        import sqlite3
        store.close()
        for f in Path(_tmp).glob("jobs.db*"):
            f.unlink()
        con = sqlite3.connect(str(config.DB_FILE))
        con.executescript(store.SCHEMA.replace(",\n  posted_kind TEXT);", ");"))   # a database from version 1.0
        con.execute("INSERT INTO jobs(uid,title,first_seen,posted_at,kind) VALUES('a:1','Old job',1,1798300000,'company')")
        con.commit(); con.close()
        row = store.job("a:1")
        self.assertIsNone(row["posted_kind"])
        self.assertTrue(notify.when(row).startswith("Posted "))
        store.close()
        for f in Path(_tmp).glob("jobs.db*"):
            f.unlink()


class ConnectTest(unittest.TestCase):
    """Connecting companies that had no reader: every route is tried live, failures get a reason."""

    def setUp(self):
        reset_state()
        self.w = w = make_world()
        from jobagent import net, sources
        net._robots.clear()
        net.resolve_short = lambda url, hops=3: self.short.get(url, url)
        from jobagent import connect as connect_mod
        connect_mod._connect_startupjobs = lambda: {"ok": False, "error": "skipped in tests"}
        connect_mod._probe_alljobs = lambda: []
        sources.time.sleep = lambda s: None
        self.short = {}
        self._polak = list(POLAK["companies"])
        self.addCleanup(lambda: POLAK.__setitem__("companies", self._polak))
        extra = [
            ("Intel", "https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs", "https://intel.example/careers", 43),
            ("Kodem Security", "https://kodem.bamboohr.com/careers/list", "https://kodem.example/careers", 4),
            ("WidgetCo", "https://widgetco.example/careers", "https://widgetco.example/careers", 3),
            ("StaticCo", "https://staticco.example/careers", "https://staticco.example/careers", 2),
            ("ScriptCo", "https://scriptco.example/careers", "https://scriptco.example/careers", 5),
            ("BlockedCo", "https://blockedco.example/careers", "https://blockedco.example/careers", 6),
            ("RobotsCo", "https://robotsco.example/jobs/search?q=1", "https://robotsco.example/jobs/search?q=1", 9),
        ]
        POLAK["companies"] = POLAK["companies"][:8] + [
            {"name": n, "sourceUrl": s, "careersUrl": c, "openPositions": e} for n, s, c, e in extra]
        # Workday: location filter values, list, job page (same shapes as the real answers)
        def wd_list(url):
            return {"total": 2, "facets": [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "descriptor": "Locations",
                    "values": [{"descriptor": "Haifa, Israel", "id": "IL1", "count": 2}, {"descriptor": "Santa Clara, US", "id": "US1", "count": 9}]}]}],
                    "jobPostings": [{"title": "Graduate Software Engineer", "externalPath": "/job/Haifa/Grad_1", "locationsText": "Haifa, Israel", "postedOn": "Posted 3 Days Ago"},
                                    {"title": "Payroll Accountant", "externalPath": "/job/Haifa/Pay_2", "locationsText": "Haifa, Israel", "postedOn": "Posted 30+ Days Ago"}]}
        w.boards["https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs"] = wd_list
        w.boards["https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/job/"] = {"jobPostingInfo": {
            "jobDescription": "<p>ENTRY MUST:Python,C++ YEARS:0 " + "x" * 100 + "</p>", "location": "Haifa, Israel", "startDate": "2026-12-24"}}
        w.boards["https://intel.example/careers"] = "<html><body><p>" + "Careers at Intel. " * 30 + "</p></body></html>"
        w.boards["https://kodem.bamboohr.com/careers/list"] = {"result": [
            {"id": "27", "jobOpeningName": "Backend Developer", "departmentLabel": "R&D", "location": {"city": "Tel Aviv", "state": None}, "atsLocation": {}, "isRemote": None},
            {"id": "28", "jobOpeningName": "Account Executive", "departmentLabel": "Sales", "location": {"city": "New York", "state": "New York"}, "atsLocation": {}}]}
        w.boards["https://kodem.bamboohr.com/careers/27/detail"] = {"result": {"jobOpening": {
            "description": "<p>MUST:Python,Docker YEARS:1 " + "y" * 100 + "</p>", "datePosted": "2026-12-20",
            "location": {"city": "Tel Aviv", "addressCountry": "Israel"}, "jobOpeningShareUrl": "https://kodem.bamboohr.com/careers/27"}}}
        w.boards["https://kodem.example/careers"] = "<html><body>" + "<p>We hire.</p>" * 40 + "</body></html>"
        # a company site that embeds the Comeet widget
        w.boards["https://widgetco.example/careers"] = ('<html><body><p>%s</p><script>COMEET.init({"token": "ABCDEF0123456789ABCDEF0123", '
                                                       '"company-uid": "A1.00B"});</script></body></html>' % ("Join us. " * 40))
        w.boards["https://www.comeet.co/careers-api/2.0/company/A1.00B/positions"] = [comeet_job(7, "Junior Frontend Developer", "ENTRY MUST:React YEARS:0", city="Haifa")]
        # a plain company page: links, one level of "all positions", and a job with no page of its own
        w.boards["https://staticco.example/careers/all"] = ('<html><body><p>%s</p><a href="/careers/data-engineer">Data Engineer<br>Tel Aviv</a></body></html>' % ("Open roles. " * 30))
        w.boards["https://staticco.example/careers/backend-developer"] = ('<html><head><title>Job</title></head><body><nav>Menu Home About</nav>'
            '<h1>Backend Developer</h1><p>ENTRY MUST:Python,FastAPI YEARS:0 ' + "z" * 150 + '</p><footer>Copyright</footer></body></html>')
        w.boards["https://staticco.example/careers/data-engineer"] = "<html><body><h1>Data Engineer</h1><p>We need 4+ years of experience with Python and SQL. " + "q" * 150 + "</p></body></html>"
        w.boards["https://staticco.example/careers"] = ('<html><body><nav><a href="/about">About us</a></nav><p>%s INLINEJOB Inline QA Engineer needs MUST:Python,pytest YEARS:0</p>'
            '<a href="/careers/backend-developer"><h3>Backend Developer</h3><span>Tel Aviv</span></a>'
            '<a href="/careers/backend-developer">View details</a><a href="/careers/all">All positions</a>'
            '<a href="/blog/post">Why we love our culture</a></body></html>' % ("Work with us. " * 30))
        w.boards["https://scriptco.example/careers"] = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        w.boards["https://robotsco.example/robots.txt"] = "User-agent: *\nDisallow: /jobs/search\nAllow: /jobs/view/\n"
        w.boards["https://robotsco.example/jobs/search"] = "<html>never read</html>"
        self.blocked = "https://blockedco.example/careers"

    def test_connect_then_scan(self):
        w = self.w
        from jobagent import connect, net
        real_fetch = w.fetch

        def fetch(url, *a, **k):
            if url.startswith(self.blocked):
                return 403, b"<html>Just a moment...</html>"
            return real_fetch(url, *a, **k)
        net.fetch = fetch
        from jobagent import sources
        real_detect = sources.detect_more
        sources.detect_more = lambda url: None       # as on a database made before these readers existed
        scan.import_company_list(force=True)
        sources.detect_more = real_detect
        before = notify.company_counts()
        connect.run()
        with open(connect.REPORT, encoding="utf-8") as f:
            rep = {r["name"]: r for r in json.load(f)["results"]}
        chosen = {n: (r["chosen"] or {}).get("ats") for n, r in rep.items()}
        self.assertEqual(chosen["Intel"], "workday")
        self.assertEqual(chosen["Kodem Security"], "bamboohr")
        self.assertEqual(chosen["WidgetCo"], "comeet")             # found the widget's company id and token on the page
        self.assertEqual(chosen["StaticCo"], "page")
        self.assertIsNone(chosen["ScriptCo"])
        self.assertIn("JavaScript", rep["ScriptCo"]["reason"])
        self.assertIsNone(chosen["BlockedCo"])
        self.assertIn("browser check (HTTP 403)", rep["BlockedCo"]["reason"])
        self.assertIsNone(chosen["RobotsCo"])
        self.assertIn("robots.txt", rep["RobotsCo"]["reason"])
        self.assertIn("Disallow: /jobs/search", rep["RobotsCo"]["robots"])
        self.assertNotIn("https://robotsco.example/jobs/search", "".join(w.ai_calls))   # a forbidden page is never fetched
        after = notify.company_counts()
        self.assertEqual(after["new"], before["new"] + 4 + 2)      # four connected + Wix and the HUJI board added
        say("/not_included")
        text = w.sent[-1]["text"]
        # only a company where every way was tried is listed with its link; the rest are named as still open
        listed, still = text.split("Still being connected")
        self.assertIn("Rafael", listed)
        self.assertIn("polak.short.gy/jobs-rafael", listed)
        self.assertIn("browser check", listed)
        for name in ("ScriptCo", "BlockedCo", "RobotsCo"):
            self.assertNotIn(name, listed)
            self.assertIn(name, still)
        self.assertTrue(rep["Rafael"]["final"])
        for name in ("Intel", "Kodem Security", "WidgetCo", "StaticCo"):
            self.assertNotIn(">%s<" % name, text)

        # the agent keeps trying the open ones by itself; after four failed days they become final, with link and reason
        w.sent.clear()
        for _ in range(4):
            connect.auto_round()
        note = [m["text"] for m in w.sent if "Company connections updated" in m.get("text", "")]
        self.assertEqual(len(note), 1)
        self.assertIn("ScriptCo", note[0])
        say("/not_included")
        listed = w.sent[-1]["text"].split("Everything that IS included")[0]
        for needle in ("ScriptCo", "scriptco.example/careers", "JavaScript", "BlockedCo", "RobotsCo", "four separate days"):
            self.assertIn(needle, listed)
        self.assertNotIn("Still being connected", listed)
        self.assertGreater(store.kv_get("autoconnect_next", 0), store.now() + 86400)
        self.assertEqual(connect.run(auto=True)["final"], [])           # settled companies are not asked again

        # the scan now reads them: job pages are fetched only for jobs worth reading
        n_ai = len(w.ai_calls)
        w.sent.clear()
        scan.run_scan()
        jobs = {r["title"]: r for r in store.db().execute("SELECT * FROM jobs")}
        self.assertEqual(jobs["Graduate Software Engineer"]["tier"], "strong")       # Workday, description from the job page
        self.assertEqual(jobs["Graduate Software Engineer"]["location"], "Haifa, Israel")
        self.assertEqual(jobs["Payroll Accountant"]["skip_reason"], "not software")
        self.assertEqual(jobs["Backend Developer"]["tier"], "strong")                # one of BambooHR / StaticCo
        self.assertEqual(jobs["Account Executive"]["skip_reason"], "outside Israel")
        self.assertEqual(jobs["Junior Frontend Developer"]["tier"], "strong")        # Comeet widget
        self.assertEqual(jobs["Data Engineer"]["decided_by"], "rule")                # found one level down, asks 4 years
        self.assertEqual(jobs["Inline QA Engineer"]["tier"], "strong")               # described on the careers page itself
        static = [r for r in store.db().execute("SELECT * FROM jobs WHERE company='StaticCo' AND title='Backend Developer'")][0]
        self.assertNotIn("Menu Home About", static["description"])                   # navigation is left out
        self.assertIn("FastAPI", static["description"])
        # a careers page is sent to the AI again only when its links change
        scan.run_scan()
        page_calls = [c for c in w.ai_calls if c.startswith("PAGE TEXT")]
        scan.run_scan()
        self.assertEqual(len([c for c in w.ai_calls if c.startswith("PAGE TEXT")]), len(page_calls))
        self.assertGreater(len(w.ai_calls), n_ai)



class MoreReadersTest(unittest.TestCase):
    """Readers added in the second round, each against the shape of the real answers."""

    def setUp(self):
        reset_state()
        self.w = make_world()
        from jobagent import net, sources
        net._robots.clear()
        sources.time.sleep = lambda s: None

    def test_robots_longest_rule_wins(self):
        from jobagent import net
        rules = net._parse_robots("User-agent: *\nDisallow: /\nAllow: /$\nAllow: /careers\nAllow: /api/pcsx\n")
        self.assertTrue(net._robots_allows(rules, "/api/pcsx/search?domain=x.com"))
        self.assertTrue(net._robots_allows(rules, "/careers/job/1"))
        self.assertFalse(net._robots_allows(rules, "/api/apply/v2/jobs"))
        self.assertFalse(net._robots_allows(net._parse_robots("User-agent: LinkedInBot\nAllow: /\nUser-agent: *\nDisallow: /\n"), "/company/x"))
        self.assertFalse(net._robots_allows(net._parse_robots("User-agent: *\nDisallow: /*?page=\n"), "/jobs?page=2"))

    def test_eightfold_reads_all_pages_then_rests(self):
        w = self.w
        from jobagent import sources
        host = "jobs.chipco.example"
        w.boards["https://%s/robots.txt" % host] = "User-agent: *\nDisallow: /\nAllow: /api/pcsx\n"
        calls = []

        def search(url):
            calls.append(url)
            start = int(url.rsplit("start=", 1)[1])
            rows = [{"id": 900 + i, "name": "Software Engineer %d" % i, "locations": ["Israel, Yokneam"],
                     "standardizedLocations": ["Yokne'am Illit, North District, IL"], "postedTs": 1797465600, "department": "SW"} for i in range(13)]
            rows[12] = dict(rows[12], locations=["US, CA, Santa Clara"], standardizedLocations=["Santa Clara, CA, US"])
            return {"data": {"positions": rows[start:start + 10], "count": 13}}
        w.boards["https://%s/api/pcsx/search" % host] = search
        w.boards["https://%s/api/pcsx/position_details" % host] = {"data": {"jobDescription": "<p>ENTRY MUST:Python YEARS:0 " + "x" * 90 + "</p>"}}
        det = sources.detect_more("https://%s/api/pcsx/search?domain=chipco.com&query=&location=Israel" % host)
        self.assertEqual(det["ats"], "eightfold")
        jobs = sources.fetch_board("eightfold", host, "", det["extra"])
        self.assertEqual(len(jobs), 12)                      # the job outside Israel is dropped
        self.assertEqual(len(calls), 2)
        self.assertEqual(jobs[0]["url"], "https://%s/careers/job/900" % host)
        sources.fetch_detail(jobs[0])
        self.assertIn("MUST:Python", jobs[0]["description"])
        sources.fetch_board("eightfold", host, "", det["extra"])
        self.assertEqual(len(calls), 3)                      # nothing changed: one request, not a full read

    def test_xml_feed_and_phenom_and_embedded(self):
        w = self.w
        from jobagent import sources
        w.boards["https://feed.example/jobs/feed.xml"] = (
            "<jobs><updated>x</updated>"
            "<job><published>2026-12-20T10:00:00Z</published><jobid>11</jobid><title>Software Engineer, Early Career</title>"
            "<description>&lt;p&gt;ENTRY MUST:Python YEARS:0&lt;/p&gt;</description><url>https://feed.example/jobs/11</url>"
            "<locations><location><city>Tel Aviv</city><state></state><country>Israel</country></location></locations></job>"
            "<job><published>2026-12-20</published><jobid>12</jobid><title>Sales Lead</title><description>x</description>"
            "<url>https://feed.example/jobs/12</url><locations><location><city>Zurich</city><country>Switzerland</country></location></locations></job></jobs>")
        jobs = sources.fetch_board("xmlfeed", "feed", "", {"url": "https://feed.example/jobs/feed.xml", "country": "IL"})
        self.assertEqual([j["title"] for j in jobs], ["Software Engineer, Early Career"])
        self.assertIn("MUST:Python", jobs[0]["description"])
        self.assertTrue(jobs[0]["posted_at"])

        page = ('<html><script>phApp.ddo = {"x":1,"eagerLoadRefineSearch":{"status":200,"hits":2,"totalHits":2,"data":{"jobs":['
                '{"jobId":"771","title":"Software Engineer I","city":"Haifa","country":"Israel","multi_location":["Haifa, Israel"],'
                '"descriptionTeaser":"Join the team","postedDate":"2026-12-19T00:00:00.000+0000"},'
                '{"jobId":"772","title":"Engineer","city":"Pune","country":"India","multi_location":["Pune, India"]}]}}};</script></html>')
        w.boards["https://careers.netco.example/global/en/search-results"] = page
        w.boards["https://careers.netco.example/global/en/job/771"] = (
            '<html><script>phApp.ddo = {"jobDetail":{"status":200,"data":{"job":{"description":"<p>MUST:C++ YEARS:1 %s</p>"}}}};</script></html>' % ("d" * 200))
        jobs = sources.fetch_board("phenom", "netco", "", {"base": "https://careers.netco.example/global/en"})
        self.assertEqual([j["ext_id"] for j in jobs], ["771"])
        sources.fetch_detail(jobs[0])
        self.assertIn("MUST:C++", jobs[0]["description"])

        w.boards["https://gameco.example/careers/positions"] = (
            '<html><script>self.push("{\\"departments\\":{\\"Eng\\":[{\\"title\\":\\"Graphics Engineer\\",\\"locations\\":[\\"Tel Aviv, Israel\\"],'
            '\\"locationKeys\\":[\\"isr\\"],\\"department\\":\\"Eng\\",\\"type\\":\\"Full-time\\",\\"id\\":\\"R-1\\",\\"externalUrl\\":'
            '\\"https://gameco.wd1.myworkdayjobs.com/Game/job/Tel-Aviv/Graphics-Engineer_R-1\\"},{\\"title\\":\\"Writer\\",\\"locations\\":[\\"Montreal, Canada\\"],'
            '\\"department\\":\\"Mkt\\",\\"id\\":\\"R-2\\",\\"externalUrl\\":\\"https://gameco.wd1.myworkdayjobs.com/Game/job/Montreal/Writer_R-2\\"}]}}")</script></html>')
        from jobagent import connect
        rx = dict(connect.OVERRIDES)["unity"][1]["extra"]["rx"]
        jobs = sources.fetch_board("embedded", "gameco", "", {"url": "https://gameco.example/careers/positions", "country": "IL", "rx": rx})
        self.assertEqual([j["title"] for j in jobs], ["Graphics Engineer"])
        self.assertEqual(jobs[0]["detail"]["url"], "https://gameco.wd1.myworkdayjobs.com/wday/cxs/gameco/Game/job/Tel-Aviv/Graphics-Engineer_R-1")

    def test_job_pages_that_cannot_be_read_keep_the_title(self):
        w = self.w
        w.boards["https://fruitco.example/search"] = (
            '<html><body><p>%s</p><a href="/details/1/software-engineer">Software Engineer</a>'
            '<a href="/details/2/senior-software-engineer">Senior Software Engineer</a>'
            '<a href="/details/3/retail-specialist">Retail Specialist</a></body></html>' % ("Jobs. " * 60))
        det = {"ats": "page", "board": "fruitco.example/search", "region": "",
               "extra": {"url": "https://fruitco.example/search", "link_pattern": r"/details/\d", "country": "IL"}}
        store.upsert_company("FruitCo", "https://fruitco.example/search", det, "user")
        n_ai = len(w.ai_calls)
        scan.scan_companies(config.settings())               # the job pages answer 404: nothing to read
        jobs = {r["title"]: r for r in store.db().execute("SELECT * FROM jobs WHERE company='FruitCo'")}
        self.assertEqual(jobs["Software Engineer"]["tier"], "unclear")
        self.assertIn("only the title is known", jobs["Software Engineer"]["reason"])
        self.assertEqual(jobs["Senior Software Engineer"]["tier"], "rejected")
        self.assertEqual(jobs["Retail Specialist"]["skip_reason"], "not software")
        self.assertEqual(len(w.ai_calls), n_ai)              # judged by title: no AI call

    def test_script_text_and_base_address(self):
        from jobagent import pages
        html = ('<html><head><base href="https://big.example/about/careers/applications/"></head><body>'
                '<a href="jobs/results/123-swe?location=Israel">Software Engineer</a></body></html>')
        self.assertEqual(pages.links_of(html, "https://big.example/about/careers/applications/jobs/results?location=Israel")[0][1],
                         "https://big.example/about/careers/applications/jobs/results/123-swe?location=Israel")
        data = json.dumps({"loaderData": {"jobDetails": {"jobSummary": "Build compilers with a small team in Herzliya, every single day.",
                                                         "minimumQualifications": "<li>BSc in Computer Science and 1 year of C++ experience</li>"}}})
        text = pages.script_text("<script>window.__staticRouterHydrationData = JSON.parse(%s);</script>" % json.dumps(data))
        self.assertIn("Build compilers", text)
        self.assertIn("1 year of C++", text)

    def test_paged_feed_with_sap_dates(self):
        w = self.w
        from jobagent import sources
        calls = []

        def feed(url):
            calls.append(url)
            skip = int(url.rsplit("$skip=", 1)[1])
            rows = [{"TenderNumber": str(1000 + i), "TenderName": "מפתח/ת תוכנה %d" % i, "JobName": "מפתח", "JobDes": "פיתוח מערכות",
                     "JobRequirements": "תואר ראשון במדעי המחשב", "LocationName": "ירושלים", "OfficeName": "משרד האוצר",
                     "TenderPublicationDate": "/Date(1795996800000)/"} for i in range(3)]
            return {"d": {"results": rows[skip:skip + 2]}}
        w.boards["https://gov.example/odata/SearchDataIdSet"] = feed
        cfg = {"url": "https://gov.example/odata/SearchDataIdSet?$format=json", "page_size": 2, "page_tpl": "&$top={size}&$skip={skip}",
               "hours": 6, "list": "d.results", "id": "TenderNumber", "title": "TenderName", "code": "TenderNumber", "country": "IL",
               "desc": [("Role", "JobName"), ("", "JobDes"), ("Requirements", "JobRequirements")], "loc": ["LocationName"],
               "date": "TenderPublicationDate", "dept": "OfficeName", "home": "https://gov.example/"}
        jobs = sources.fetch_board("jsonfeed", "gov", "", cfg)
        self.assertEqual(len(jobs), 3)
        self.assertEqual(len(calls), 2)
        self.assertIn("תואר ראשון", jobs[0]["description"])
        self.assertEqual(jobs[0]["posted_at"], 1795996800 + 12 * 3600)
        sources.fetch_board("jsonfeed", "gov", "", cfg)
        self.assertEqual(len(calls), 2)                      # read again only after six hours

    def test_builtin_job_board_and_documented_api(self):
        w = self.w
        from jobagent import connect, net, sources
        connect.ensure_sites()
        connect.ensure_sites()                               # adding twice changes nothing
        rows = store.companies("origin='site'")
        self.assertEqual([r["name"] for r in rows], ["HUJI Career (Hebrew University)"])
        calls = []

        def wp(url):
            calls.append(url)
            if "offset=0" not in url:
                return []
            return [{"id": 8706, "date": "2026-12-20T10:00:00", "link": "https://hujicareer.co.il/jobs/8706/",
                     "title": {"rendered": "סטודנט/ית לפיתוח תוכנה"}, "content": {"rendered": "<p>ENTRY MUST:Python YEARS:0 %s</p>" % ("ה" * 90)}},
                    {"id": 8707, "date": "2026-12-19T10:00:00", "link": "https://hujicareer.co.il/jobs/8707/",
                     "title": {"rendered": "מתמחה בעריכת דין"}, "content": {"rendered": "<p>משפטים</p>"}}]
        w.boards["https://hujicareer.co.il/wp-json/wp/v2/jobs"] = wp
        jobs = sources.fetch_board("jsonfeed", rows[0]["board"], "", json.loads(rows[0]["extra"]))
        self.assertEqual(len(jobs), 2)
        self.assertTrue(jobs[0]["strict"])
        scan.scan_companies(config.settings())
        got = {r["title"]: r for r in store.db().execute("SELECT * FROM jobs WHERE company LIKE 'HUJI%'")}
        self.assertEqual(got["מתמחה בעריכת דין"]["skip_reason"], "not software")       # a job board: only software titles are read
        self.assertEqual(got["סטודנט/ית לפיתוח תוכנה"]["state"], "pending")
        # a documented public API is read even where robots.txt speaks to page crawlers
        w.boards["https://api.smartrecruiters.com/robots.txt"] = "User-agent: *\nDisallow: /\n"
        net._robots.clear()
        self.assertTrue(net.allowed("https://api.smartrecruiters.com/v1/companies/Wix2/postings?country=il"))
        w.boards["https://other.example/robots.txt"] = "User-agent: *\nDisallow: /\n"
        self.assertFalse(net.allowed("https://other.example/v1/jobs"))

    def test_startup_jobs(self):
        from jobagent import sources
        asked = []

        def fake_call(endpoint, method, params=None, notify=False):
            asked.append(params)
            args = params["arguments"]
            if params["name"] == "get_job":
                return {"content": [{"type": "text", "text": json.dumps({"id": args["id"], "description": "<p>ENTRY MUST:Python YEARS:0 %s</p>" % ("s" * 90)})}]}
            if args.get("cursor") or args.get("workplace_type"):
                return {"structuredContent": {"jobs": []}}
            return {"structuredContent": {"jobs": [{"id": 5, "title": "Junior Software Engineer", "company": {"name": "Seedling"},
                                                    "location": "Tel Aviv", "country": "IL", "workplace_type": "hybrid",
                                                    "url": "https://startup.jobs/junior-software-engineer-seedling-5",
                                                    "published_at": "2026-12-22T08:00:00Z"}], "next_cursor": "abc"}}
        real = sources.mcp_call
        self.addCleanup(lambda: setattr(sources, "mcp_call", real))
        sources.mcp_call = fake_call
        jobs = sources.fetch_board("startupjobs", "israel-remote", "", {})
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Seedling")
        self.assertTrue(jobs[0]["strict"])
        self.assertIn("posted_after", asked[0]["arguments"])
        sources.fetch_detail(jobs[0])
        self.assertIn("MUST:Python", jobs[0]["description"])



class ProvidersTest(unittest.TestCase):
    """Google first; when it reports its limit the next provider takes over."""

    def setUp(self):
        reset_state()
        self.w = w = make_world()
        for k in ("GROQ_API_KEY", "OPENROUTER_API_KEY"):
            os.environ[k] = "K-" + k
            self.addCleanup(os.environ.pop, k, None)
        w.chat["api.groq.com"] = {"models": ["whisper-large-v3", "llama-3.1-8b-instant", "llama-3.3-70b-versatile"], "nojson": True}
        w.chat["openrouter.ai"] = {"models": ["meta/llama-x:free", "google/gemini-3.1-flash-lite", "google/gemini-3.1-flash-lite-preview"]}
        from jobagent import aitest
        aitest.time.sleep = lambda s: None
        filler = " We build data tools for clinics and hospitals across the country." * 12
        for i, (title, text) in enumerate([
                ("Junior Backend Developer", "ENTRY MUST:Python YEARS:0"), ("Software Engineer", "MUST:Python,SQL YEARS:1"),
                ("Senior Platform Engineer", "MUST:Go YEARS:6"), ("מפתח/ת תוכנה", "ENTRY MUST:Python YEARS:0 דרוש מפתח"),
                ("QA Automation Engineer", "MUST:Python YEARS:2"), ("מהנדס/ת תוכנה", "MUST:Java YEARS:5 נסיון")]):
            w.acme.append(gh_job(100 + i, title, "Tel Aviv, Israel", text + filler, published=NOW_ISO))
        scan.run_scan()
        self.assertGreaterEqual(store.db().execute("SELECT count(*) FROM jobs WHERE decided_by='ai'").fetchone()[0], 4)

    def test_chain(self):
        w = self.w
        from jobagent import aitest
        self.assertEqual(ai.chain(), ["gemini"])                       # a key alone is not enough: the reading test comes first
        self.assertEqual(ai.ORDER, ["nvidia", "groq", "gemini", "cerebras", "mistral", "openrouter"])   # strongest model first, paid last
        config.save_setting("ai_order", ["gemini", "groq", "openrouter"])      # this test walks the chain from Google down
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()) as out:
            aitest.run(ask=False)
        self.assertIn("Google → Groq → OpenRouter", out.getvalue())
        self.assertEqual(ai.chain(), ["gemini", "groq", "openrouter"])
        self.assertEqual(store.kv_get("ai_ok:groq")["model"], "llama-3.3-70b-versatile")
        self.assertEqual(store.kv_get("ai_ok:openrouter")["model"], "google/gemini-3.1-flash-lite")
        self.assertNotIn("K-GROQ", out.getvalue() + json.dumps(json.loads(aitest.REPORT.read_text())))

        def new_job(n, title):
            w.acme.append(gh_job(n, title, "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
            store.kv_set("ai_pause_until", 0)
            return scan.run_scan()

        def who(title):
            row = store.db().execute("SELECT analysis, state FROM jobs WHERE title=?", (title,)).fetchone()
            return (json.loads(row["analysis"])["analysis"]["_ai"] if row["analysis"] else row["state"])

        base = ai.spent_today()                                        # testing the paid provider cost a little
        self.assertGreater(base, 0)
        new_job(201, "Junior Developer A")
        self.assertTrue(who("Junior Developer A").startswith("gemini/"))
        w.ai_fail = 429                                                # Google reports its limit
        new_job(202, "Junior Developer B")
        self.assertEqual(who("Junior Developer B"), "groq/llama-3.3-70b-versatile")
        self.assertFalse(store.kv_get("ai_ok:groq")["json"])           # it refused the JSON switch, and that is remembered
        self.assertGreater(ai.resting("gemini"), 0)
        self.assertEqual(ai.spent_today(), base)                       # free providers cost nothing
        w.chat["api.groq.com"]["fail"] = 429                           # Groq too: the paid last choice is used
        new_job(203, "Junior Developer C")
        self.assertEqual(who("Junior Developer C"), "openrouter/google/gemini-3.1-flash-lite")
        self.assertAlmostEqual(ai.spent_today() - base, 0.00158, places=4)
        config.save_setting("ai_daily_usd", 0.001)                     # the daily budget stops only the paid one
        out = new_job(204, "Junior Developer D")
        self.assertEqual(who("Junior Developer D"), "pending")
        self.assertIn("reached its limit", out["scoring"]["stopped"])
        w.ai_fail = None
        store.kv_set("ai_rest:gemini", None)
        new_job(205, "Junior Developer E")                             # Google is back: it reads both, budget or not
        self.assertTrue(who("Junior Developer D").startswith("gemini/"))
        self.assertEqual(ai.resting("gemini"), 0)
        # credits used up at the last provider: one message, and the others keep working
        config.save_setting("ai_daily_usd", 5.0)
        w.ai_fail = 429
        w.chat["openrouter.ai"]["fail"] = 402
        store.kv_set("ai_rest:groq", None)
        w.sent.clear()
        new_job(206, "Junior Developer F")
        self.assertEqual(who("Junior Developer F"), "pending")
        self.assertTrue(any("OpenRouter credits are used up" in t for t in w.texts()))
        self.assertGreater(ai.resting("openrouter"), 3600)
        say("/status")
        self.assertIn("AI providers, in order: Google", w.sent[-1]["text"])
        self.assertIn("resting", w.sent[-1]["text"])

    def test_a_provider_that_reads_differently_stays_off(self):
        w = self.w
        from jobagent import aitest
        w.chat["api.groq.com"]["analyzer"] = lambda system, user: {"is_software_role": False}
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()) as out:
            aitest.run(ask=False)
        self.assertIn("left off", out.getvalue())
        self.assertEqual(ai.chain(), ["gemini", "openrouter"])
        # a provider that passed earlier and is only out of allowance during a retest is kept
        store.kv_set("ai_ok:groq", {"model": "llama-3.3-70b-versatile", "json": True, "score": 0.8})
        w.chat["api.groq.com"]["analyzer"] = None
        w.chat["api.groq.com"]["fail"] = 429
        with contextlib.redirect_stdout(io.StringIO()) as out:
            aitest.run(ask=False)
        self.assertIn("kept on", out.getvalue())
        self.assertIn("groq", ai.chain())
        store.kv_set("ai_ok:groq", None)
        self.assertNotIn("groq", ai.chain())
        config.save_setting("ai_models", {"groq": "qwen/qwen3.8-27b"})     # a model fixed in the settings switches it on too
        self.assertIn("groq", ai.chain())
        config.save_setting("ai_models", {})
        store.kv_set("ai_rest:groq", None)
        # default order: the strongest model first; a provider that does not answer hands the posting to the next one
        for k in ("NVIDIA_API_KEY",):
            os.environ[k] = "K"
            self.addCleanup(os.environ.pop, k, None)
        store.kv_set("ai_ok:nvidia", {"model": "qwen/qwen4-35b-a3b", "json": True})
        self.assertEqual(ai.chain(), ["nvidia", "gemini", "openrouter"])
        w.acme.append(gh_job(301, "Junior Developer Z", "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
        scan.run_scan()                                                # NVIDIA is not reachable here (404): Google reads it
        row = store.db().execute("SELECT analysis FROM jobs WHERE title='Junior Developer Z'").fetchone()
        self.assertTrue(json.loads(row["analysis"])["analysis"]["_ai"].startswith("gemini/"))

    def test_side_by_side(self):
        """Each free provider reads its own postings at the same moment; the paid one is not touched."""
        w = self.w
        os.environ["NVIDIA_API_KEY"] = "K"
        self.addCleanup(os.environ.pop, "NVIDIA_API_KEY", None)
        w.chat["integrate.api.nvidia.com"] = {"models": ["qwen/qwen4-35b-a3b"], "delay": 0.15}
        w.chat["api.groq.com"]["delay"] = 0.15
        store.kv_set("ai_ok:nvidia", {"model": "qwen/qwen4-35b-a3b", "json": True})
        store.kv_set("ai_ok:groq", {"model": "llama-3.3-70b-versatile", "json": False})
        store.kv_set("ai_ok:openrouter", {"model": "google/gemini-3.1-flash-lite", "json": True})
        self.assertEqual(ai.chain(), ["nvidia", "groq", "gemini", "openrouter"])
        self.assertEqual(ai.readers(), ["nvidia", "nvidia", "groq", "gemini"])
        for i in range(12):
            w.acme.append(gh_job(400 + i, "Junior Developer P%d" % i, "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
        store.kv_set("ai_pause_until", 0)
        calls = ai.calls_today()
        scan.run_scan()
        rows = store.db().execute("SELECT analysis, state FROM jobs WHERE title LIKE 'Junior Developer P%'").fetchall()
        self.assertEqual([r["state"] for r in rows], ["scored"] * 12)
        by = {}
        for r in rows:
            who = json.loads(r["analysis"])["analysis"]["_ai"].split("/")[0]
            by[who] = by.get(who, 0) + 1
        self.assertEqual(set(by), {"nvidia", "groq", "gemini"})
        self.assertEqual(w.chat["integrate.api.nvidia.com"]["peak"], 2)       # it takes two at a time, not more
        self.assertEqual(w.chat["api.groq.com"]["peak"], 1)
        self.assertEqual(ai.calls_today() - calls, 12)                         # nothing lost in the counting
        self.assertEqual(sum(ai.used_today().get(n, 0) for n in by), sum(by.values()) + ai.used_today().get("gemini", 0) - by["gemini"])
        self.assertEqual(len([t for t in w.texts() if "Junior Developer P" in t]), 12)   # every strong match was sent once
        config.save_setting("ai_parallel", 1)                                  # one after the other again, if wanted
        self.assertEqual(ai.readers(), ["nvidia"])
        config.save_setting("ai_parallel", 6)

    def test_too_long_for_one_provider(self):
        w = self.w
        store.kv_set("ai_ok:groq", {"model": "llama-3.3-70b-versatile", "json": False})
        config.save_setting("ai_order", ["groq", "gemini", "openrouter"])

        def read(n, title):
            w.acme.append(gh_job(n, title, "Haifa, Israel", "ENTRY MUST:Python YEARS:0", published=NOW_ISO))
            store.kv_set("ai_pause_until", 0)
            scan.run_scan()
            row = store.db().execute("SELECT analysis FROM jobs WHERE title=?", (title,)).fetchone()
            return json.loads(row["analysis"])["analysis"]["_ai"].split("/")[0]

        self.assertEqual(read(501, "Junior Developer S"), "groq")
        w.chat["api.groq.com"].update(fail=429, fail_msg="Request too large for model `x` in organization `org_abc` service tier "
                                      "`on_demand` on tokens per minute (TPM): Limit 6000, Requested 9500, please reduce your message size and try again.")
        self.assertEqual(read(502, "Junior Developer T"), "gemini")           # the next provider reads that one posting
        self.assertEqual(ai.resting("groq"), 0)                                # and the first is not left alone for it
        self.assertEqual(store.kv_get("ai_tpm:groq"), 6000)                    # what it takes is remembered
        self.assertTrue(ai._fits("groq", 1000, 4096))
        self.assertFalse(ai._fits("groq", 5000, 4096))                         # so a long posting is not even offered to it
        self.assertTrue(ai._fits("gemini", 50000, 4096))
        self.assertGreater(ai._tokens("שלום" * 100), 2 * ai._tokens("abcd" * 100))
        calls = len(w.chat["api.groq.com"].get("calls", []))
        w.chat["api.groq.com"].update(fail=None, fail_msg=None)
        w.acme.append(gh_job(503, "Junior Developer U", "Haifa, Israel", "ENTRY MUST:Python YEARS:0 " + "דרישות התפקיד ניסיון " * 400, published=NOW_ISO))
        store.kv_set("ai_pause_until", 0)
        scan.run_scan()
        self.assertEqual(len(w.chat["api.groq.com"].get("calls", [])), calls)
        import time as _t
        ai._recent["groq"] = [(_t.time(), 5000)]                               # this minute's tokens are counted too
        self.assertGreater(ai._window("groq", 3000), 0)
        self.assertEqual(ai._window("groq", 500), 0)
        ai._recent.clear()
        # a real limit: the provider says how long to stay away, and that is what happens
        w.chat["api.groq.com"].update(fail=429, fail_msg="Rate limit reached for model `x` in organization `org_abc` on tokens per day (TPD): "
                                      "Limit 200000, Used 199000, Requested 3000. Please try again in 7m12.5s.")
        self.assertEqual(read(504, "Junior Developer V"), "gemini")
        self.assertTrue(425 <= ai.resting("groq") <= 436, ai.resting("groq"))
        self.assertNotIn("org_abc", store.kv_get("ai_rest:groq")["why"])
        self.assertEqual(ai._wait_hint("try again in 2h3m"), 7383)
        self.assertEqual(ai._wait_hint("Please try again in 1.5s."), 20)
        self.assertEqual(ai._wait_hint("try again in 450ms"), 0)
        self.assertEqual(ai._wait_hint("limit or credits"), 0)
        # the reading test does not hold a posting that is too long for a provider against it
        from jobagent import aitest
        rows = aitest.sample()
        w.chat["api.groq.com"].update(fail=None, fail_msg=None)
        store.kv_set("ai_rest:groq", None)
        store.kv_set("ai_tpm:groq", 0)
        from jobagent import profile as prof
        ptext = prof.to_prompt(prof.current())
        g = aitest.grade("groq", "llama-3.3-70b-versatile", rows, ptext, config.settings())
        self.assertTrue(g["passed"], g)
        self.assertEqual(g["skipped"], 1)                                      # the long Hebrew posting from above
        store.kv_set("ai_tpm:groq", 2000)                                      # now every posting is too long for it
        g = aitest.grade("groq", "llama-3.3-70b-versatile", rows, ptext, config.settings())
        self.assertEqual((g["skipped"], g["valid"], g["passed"], g["errors"]), (len(rows), 0, False, []))
        store.kv_set("ai_tpm:groq", 0)
        # a reader waits a moment for a free provider instead of paying at once
        slept = []
        ai.time.sleep = slept.append
        store.kv_set("ai_ok:openrouter", {"model": "google/gemini-3.1-flash-lite", "json": True})
        store.kv_set("ai_rest:groq", {"until": store.now() + 30, "n": 1, "why": "x"})
        store.kv_set("ai_rest:gemini", {"until": store.now() + 3000, "n": 1, "why": "x"})
        self.assertEqual(read(505, "Junior Developer W"), "openrouter")        # (the wait is switched off here, so it is still resting)
        self.assertTrue(any(28 <= x <= 31 for x in slept), slept)
        ai.time.sleep = lambda s: None
        self.assertEqual(ai._tl.patient, False)                                # only the readers wait; a chat message does not


if __name__ == "__main__":
    unittest.main()
