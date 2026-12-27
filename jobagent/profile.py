"""The profile jobs are matched against. Built from the CV, edited from Telegram, with undo."""
from __future__ import annotations

import copy
import json

from . import store
from .text import norm

LEVELS = ("strong", "working", "learning")

# Built from Mohammad_Sbetany_CV.pdf (contact details deliberately left out:
# the profile is what gets sent to the AI, the CV file itself never is).
SEED = {
    "name": "Mohammad Sbetany",
    "headline": "Software Engineering graduate; built and deployed a live AI-powered exam platform end to end",
    "degree": {"level": "bachelor", "field": "Software Engineering",
               "institution": "Azrieli College of Engineering, Jerusalem", "years": "2022-2026",
               "completed": True, "gpa": 90.26, "honors": "Dean's List, Certificate of Excellence (2022-2023)"},
    "industry_years": 0,
    "experience": [
        "Software Engineering Tutor, Azrieli College of Engineering (2023-2024): one-on-one tutoring in "
        "programming, OOP and software design. Teaching experience, not industry development years."],
    "skills": {
        "strong": ["React", "TypeScript", "JavaScript", "Python", "FastAPI", "Node.js", "Express",
                   "REST APIs", "Firebase (Auth, Firestore)", "Docker", "GitHub Actions (CI/CD)", "Git",
                   "HTML", "CSS", "Tailwind CSS", "Redux Toolkit", "React Query", "LLM API integration"],
        "working": ["Java", "C", "C++", "SQL", "relational databases", "MongoDB", "Nginx", "Linux", "Bash",
                    "Postman", "Wireshark", "Android (Java)", "pytest", "Vitest", "Vite",
                    "scikit-learn", "NumPy", "Pandas", "machine learning pipelines", "OCR",
                    "TCP/UDP sockets", "multi-threaded servers", "parallel and distributed computing"],
        "learning": [],
    },
    "areas": ["Data structures and algorithms", "OOP and design patterns", "Operating systems",
              "Computer networking", "Parallel and distributed computing", "Software security",
              "Machine learning", "DevOps"],
    "projects": [
        "ExamAI-Hebrew (final project, live in production): Hebrew RTL full-stack platform where an LLM "
        "generates exams from PDF/DOCX/PPTX/images and grades answers; classroom management, analytics; "
        "automated tests (pytest, Vitest), CI/CD with GitHub Actions, rate limiting, Docker + Nginx "
        "deployment. React 18, TypeScript, Vite, FastAPI, Firebase, OpenRouter LLM API.",
        "Volunteer Management System for an elderly home: AI-powered volunteer matching, scheduling, "
        "attendance, PDF reports, Hebrew/English. React, TypeScript, Redux Toolkit, React Query, Tailwind, Firebase.",
        "QueueBuddy: Android app in Java with QR scanning, GPS, Firebase/Firestore, foreground service.",
        "ECG arrhythmia classification: full ML pipeline on MIT-BIH, feature engineering, tuning, six models.",
        "BirdsCommunity: Node.js/Express REST backend with MongoDB.",
    ],
    "languages": {"Arabic": "native", "Hebrew": "fluent", "English": "intermediate"},
    "location": "Israel (any city), or remote",
    "notes": [],
}


# ---------------------------------------------------------------- storage

def current() -> dict:
    row = store.db().execute("SELECT profile FROM profile_versions ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        save(SEED, "Built from CV")
        return copy.deepcopy(SEED)
    return json.loads(row["profile"])


def version() -> int:
    row = store.db().execute("SELECT MAX(id) AS v FROM profile_versions").fetchone()
    return int(row["v"] or 0)


def save(profile: dict, note: str) -> int:
    cur = store.db().execute("INSERT INTO profile_versions(ts,profile,note) VALUES(?,?,?)",
                             (store.now(), json.dumps(profile, ensure_ascii=False), note))
    return cur.lastrowid


def undo():
    """Drop the latest change. Returns the note of the removed version, or None."""
    rows = store.db().execute("SELECT id,note FROM profile_versions ORDER BY id DESC LIMIT 2").fetchall()
    if len(rows) < 2:
        return None
    store.db().execute("DELETE FROM profile_versions WHERE id=?", (rows[0]["id"],))
    return rows[0]["note"]


# ---------------------------------------------------------------- views

def all_skills(p: dict) -> list:
    return [s for lvl in LEVELS for s in (p.get("skills") or {}).get(lvl, [])]


def to_prompt(p: dict) -> str:
    """Compact text for the AI. No contact details."""
    d = p.get("degree") or {}
    sk = p.get("skills") or {}
    lines = [
        "Degree: %s in %s%s%s" % (
            {"bachelor": "B.Sc.", "master": "M.Sc.", "phd": "Ph.D."}.get(d.get("level"), d.get("level") or "none"),
            d.get("field", ""), " (completed)" if d.get("completed") else " (in progress)",
            ", GPA %s" % d["gpa"] if d.get("gpa") else ""),
        "Professional software experience: %s years" % p.get("industry_years", 0),
        "Other experience: " + "; ".join(p.get("experience") or ["none"]),
        "Strong skills (used in real projects): " + ", ".join(sk.get("strong") or []),
        "Working knowledge: " + ", ".join(sk.get("working") or []),
    ]
    if sk.get("learning"):
        lines.append("Currently learning (count as partial at most): " + ", ".join(sk["learning"]))
    lines.append("CS areas studied: " + ", ".join(p.get("areas") or []))
    lines.append("Projects:\n- " + "\n- ".join(p.get("projects") or []))
    lines.append("Languages: " + ", ".join("%s (%s)" % kv for kv in (p.get("languages") or {}).items()))
    lines.append("Location: " + (p.get("location") or "Israel"))
    if p.get("notes"):
        lines.append("Notes: " + "; ".join(p["notes"]))
    return "\n".join(lines)


def to_message(p: dict) -> str:
    from .text import esc
    d = p.get("degree") or {}
    sk = p.get("skills") or {}
    out = ["<b>Your profile</b> (what jobs are matched against)", ""]
    out.append("<b>Degree:</b> %s in %s%s" % (esc(d.get("level", "")).title(), esc(d.get("field", "")),
                                              ", completed" if d.get("completed") else ", in progress"))
    out.append("<b>Industry experience:</b> %s years" % p.get("industry_years", 0))
    for lvl, label in (("strong", "Strong skills"), ("working", "Working knowledge"), ("learning", "Learning")):
        if sk.get(lvl):
            out.append("<b>%s:</b> %s" % (label, esc(", ".join(sk[lvl]))))
    out.append("<b>Languages:</b> " + esc(", ".join("%s (%s)" % kv for kv in (p.get("languages") or {}).items())))
    out.append("<b>Projects:</b> %d · <b>Other experience:</b> %d" % (len(p.get("projects") or []),
                                                                      len(p.get("experience") or [])))
    if p.get("notes"):
        out.append("<b>Notes:</b> " + esc("; ".join(p["notes"])))
    out.append("")
    out.append("To change it, just write, for example: <i>add Docker, I used it in my project</i> or "
               "<i>remove PHP</i>. Or send a new CV file. /undo reverses the last change.")
    return "\n".join(out)


# ---------------------------------------------------------------- edits

def _find(items: list, name: str):
    n = norm(name)
    for i, it in enumerate(items):
        if norm(it) == n:
            return i
    for i, it in enumerate(items):
        ni = norm(it)
        if n and (ni.startswith(n + " ") or n in ni.split(" ") or (len(n) > 5 and n in ni)):
            return i
    return None


def apply_ops(p: dict, ops: list) -> tuple:
    """Apply edit operations. Returns (new_profile, [human descriptions of what changed])."""
    p = copy.deepcopy(p)
    p.setdefault("skills", {})
    for lvl in LEVELS:
        p["skills"].setdefault(lvl, [])
    done = []
    for op in ops or []:
        kind = (op.get("op") or "").lower()
        name = str(op.get("name") or op.get("text") or "").strip()
        if kind == "add_skill" and name:
            level = op.get("level") if op.get("level") in LEVELS else "working"
            for lvl in LEVELS:
                i = _find(p["skills"][lvl], name)
                if i is not None and norm(p["skills"][lvl][i]) == norm(name):
                    p["skills"][lvl].pop(i)
            p["skills"][level].append(name)
            done.append("Add skill: %s (%s)" % (name, {"strong": "strong", "working": "working knowledge",
                                                         "learning": "learning"}[level]))
        elif kind == "remove_skill" and name:
            for lvl in LEVELS:
                i = _find(p["skills"][lvl], name)
                if i is not None:
                    done.append("Remove skill: %s" % p["skills"][lvl].pop(i))
                    break
        elif kind == "set_industry_years":
            try:
                p["industry_years"] = float(op.get("value"))
                done.append("Industry experience: %g years" % p["industry_years"])
            except (TypeError, ValueError):
                pass
        elif kind in ("add_experience", "add_project", "add_note") and name:
            field = {"add_experience": "experience", "add_project": "projects", "add_note": "notes"}[kind]
            p.setdefault(field, []).append(name)
            done.append("Add %s: %s" % (field.rstrip("s"), name))
        elif kind in ("remove_experience", "remove_project", "remove_note") and name:
            field = {"remove_experience": "experience", "remove_project": "projects", "remove_note": "notes"}[kind]
            i = _find(p.get(field) or [], name)
            if i is not None:
                done.append("Remove %s: %s" % (field.rstrip("s"), p[field].pop(i)[:80]))
        elif kind == "set_language" and name:
            p.setdefault("languages", {})[name] = str(op.get("level") or "intermediate")
            done.append("Language: %s (%s)" % (name, p["languages"][name]))
        elif kind == "remove_language" and name:
            for k in list(p.get("languages") or {}):
                if norm(k) == norm(name):
                    p["languages"].pop(k)
                    done.append("Remove language: %s" % k)
        elif kind == "set_degree":
            for f in ("level", "field", "institution", "completed", "gpa"):
                if op.get(f) is not None:
                    p.setdefault("degree", {})[f] = op[f]
            done.append("Degree: %s in %s" % (p["degree"].get("level"), p["degree"].get("field")))
        elif kind == "set_headline" and name:
            p["headline"] = name
            done.append("Headline: %s" % name)
    return p, done


def diff(old: dict, new: dict) -> list:
    """Readable list of differences between two profiles (used when a new CV is uploaded)."""
    out = []
    a, b = {norm(s): s for s in all_skills(old)}, {norm(s): s for s in all_skills(new)}
    added = [b[k] for k in b if k not in a]
    removed = [a[k] for k in a if k not in b]
    if added:
        out.append("Added skills: " + ", ".join(added))
    if removed:
        out.append("Removed skills: " + ", ".join(removed))
    if (old.get("degree") or {}) != (new.get("degree") or {}):
        d = new.get("degree") or {}
        out.append("Degree: %s in %s%s" % (d.get("level"), d.get("field"), ", completed" if d.get("completed") else ""))
    if old.get("industry_years") != new.get("industry_years"):
        out.append("Industry experience: %s → %s years" % (old.get("industry_years"), new.get("industry_years")))
    for f, label in (("projects", "Projects"), ("experience", "Experience entries")):
        if len(old.get(f) or []) != len(new.get(f) or []):
            out.append("%s: %d → %d" % (label, len(old.get(f) or []), len(new.get(f) or [])))
    if (old.get("languages") or {}) != (new.get("languages") or {}):
        out.append("Languages: " + ", ".join("%s (%s)" % kv for kv in (new.get("languages") or {}).items()))
    return out


def normalise(p: dict) -> dict:
    """Make an AI-parsed profile safe to store: right shape, no contact details."""
    base = copy.deepcopy(SEED)
    out = {
        "name": str(p.get("name") or base["name"]),
        "headline": str(p.get("headline") or ""),
        "degree": p.get("degree") if isinstance(p.get("degree"), dict) else base["degree"],
        "industry_years": p.get("industry_years") if isinstance(p.get("industry_years"), (int, float)) else 0,
        "experience": [str(x) for x in (p.get("experience") or [])],
        "skills": {lvl: [str(x) for x in ((p.get("skills") or {}).get(lvl) or [])] for lvl in LEVELS},
        "areas": [str(x) for x in (p.get("areas") or [])],
        "projects": [str(x) for x in (p.get("projects") or [])],
        "languages": {str(k): str(v) for k, v in (p.get("languages") or {}).items()},
        "location": str(p.get("location") or base["location"]),
        "notes": [str(x) for x in (p.get("notes") or [])],
    }
    return out
