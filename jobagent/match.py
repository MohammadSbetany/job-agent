"""Fixed decision rules. The AI extracts requirements; this file decides.

Tiers:
  strong     - sent at once
  try        - "worth a try", in the daily summary
  unclear    - years not stated, in the daily summary with a warning
  rejected   - listed in the daily summary with the reason
  irrelevant - not a software job (only counted)
"""
from __future__ import annotations

TIER_LABEL = {"strong": "Strong match", "try": "Worth a try", "unclear": "Years not stated",
              "rejected": "Rejected", "irrelevant": "Not a software job"}


def _fmt_years(y) -> str:
    return ("%g" % y) if y is not None else "?"


def _status_lists(items):
    have, partial, missing = [], [], []
    for it in items or []:
        if not isinstance(it, dict) or not it.get("req"):
            continue
        st = str(it.get("status") or "missing").lower()
        (have if st == "have" else partial if st == "partial" else missing).append(str(it["req"]))
    return have, partial, missing


def decide(a: dict, cfg: dict, loc_class: str = "", israel_ok: bool = False) -> dict:
    """Turn an AI analysis into a tier, a score (0-100) and a human reason."""
    a = a or {}
    have, partial, missing = _status_lists(a.get("must_have"))
    n_have, n_part, n_miss = _status_lists(a.get("nice_to_have"))
    n = len(have) + len(partial) + len(missing)
    cov = (len(have) + 0.5 * len(partial)) / n if n else 1.0
    max_years = float(cfg["max_years"])
    flags, gaps = [], []

    def result(tier, reason, years_factor=0.7):
        score = int(round(100 * (0.65 * cov + 0.35 * years_factor)))
        return {"tier": tier, "score": max(0, min(100, score)), "reason": reason, "coverage": round(cov, 2),
                "have": have, "partial": partial, "missing": missing, "nice_missing": n_miss,
                "flags": flags, "gaps": gaps, "min_years": years, "n_must": n}

    years = a.get("min_years")
    if not isinstance(years, (int, float)) or isinstance(years, bool):
        years = None
    seniority = str(a.get("seniority") or "unknown").lower()
    entry = bool(a.get("entry_level")) or seniority in ("intern", "junior")
    if years is None and entry:
        years = 0.0

    if not a.get("is_software_role"):
        return result("irrelevant", "not a software role")

    # ---- warnings that never reject
    if a.get("security_clearance"):
        flags.append("needs a security clearance")
    for lang in a.get("languages") or []:
        if isinstance(lang, dict) and str(lang.get("status")).lower() == "partial":
            flags.append("asks for %s %s" % (lang.get("level") or "strong", lang.get("lang") or "language"))

    # ---- hard stops
    work = str(a.get("work_location") or "unknown").lower()
    elig = str(a.get("israel_eligible") or "unclear").lower()
    if loc_class == "israel":
        work, elig = "israel", "yes"
    elif israel_ok and work != "abroad":
        elig = "yes"
    if work == "abroad" or elig == "no":
        note = a.get("location_note") or "not open to people in Israel"
        return result("rejected", "location: %s" % note, 0.5)
    if a.get("requires_enrolled_student") and not cfg.get("allow_student_only_roles"):
        return result("rejected", "for current students only", 0.5)
    deg = a.get("degree") if isinstance(a.get("degree"), dict) else {}
    if str(deg.get("required")).lower() in ("master", "phd") and str(deg.get("status")).lower() != "have":
        return result("rejected", "requires a %s degree" % ("master's" if deg.get("required") == "master" else "PhD"), 0.4)
    for lang in a.get("languages") or []:
        if isinstance(lang, dict) and str(lang.get("status")).lower() == "missing":
            return result("rejected", "requires %s" % (lang.get("lang") or "another language"), 0.4)
    if years is not None and years > max_years:
        yf = max(0.0, 0.6 - 0.2 * (years - max_years))
        return result("rejected", "asks for %s+ years (your limit is %g)" % (_fmt_years(years), max_years), yf)
    if years is None and seniority in ("senior", "lead"):
        return result("rejected", "senior-level role, years not stated", 0.2)

    # ---- years and skills together
    if missing:
        gaps.append("missing: " + ", ".join(missing[:4]) + (" +%d" % (len(missing) - 4) if len(missing) > 4 else ""))
    if partial:
        gaps.append("partly: " + ", ".join(partial[:3]))
    skills_txt = ("%d of %d must-have skills%s" % (len(have), n, " (+%d partly)" % len(partial) if partial else "")) \
        if n else "no specific skills listed"

    if years is None:
        if cov >= cfg["try_coverage"]:
            return result("unclear", "years not stated · " + skills_txt, 0.7)
        return result("rejected", "years not stated and most key skills are missing · " + skills_txt, 0.7)

    strong_years = float(cfg["strong_max_years"])
    if years <= strong_years:
        yf = 1.0
        ytxt = "no experience required" if years == 0 else "asks for %s year%s" % (_fmt_years(years), "" if years == 1 else "s")
        if cov >= cfg["strong_coverage"]:
            tier = "strong"
            if work == "remote" and elig != "yes":
                tier = "try"
                flags.append("check that remote includes Israel")
            return result(tier, "%s · %s" % (ytxt, skills_txt), yf)
        if cov >= cfg["try_coverage"]:
            if work == "remote" and elig != "yes":
                flags.append("check that remote includes Israel")
            return result("try", "%s · %s" % (ytxt, skills_txt), yf)
        return result("rejected", "%s, but most key skills are missing · %s" % (ytxt, skills_txt), yf)

    # between strong_years and max_years (the stretch zone)
    span = max(0.01, max_years - strong_years)
    yf = 1.0 - 0.4 * min(1.0, (years - strong_years) / span)
    ytxt = "asks for %s years" % _fmt_years(years)
    if cov >= cfg["try_coverage_at_max_years"]:
        if work == "remote" and elig != "yes":
            flags.append("check that remote includes Israel")
        return result("try", "%s · %s" % (ytxt, skills_txt), yf)
    return result("rejected", "%s and several key skills are missing · %s" % (ytxt, skills_txt), yf)


def rule_reject(years: float, cfg: dict) -> dict:
    """Decision made without AI: the text plainly asks for more years than the limit."""
    yf = max(0.0, 0.6 - 0.2 * (years - float(cfg["max_years"])))
    return {"tier": "rejected", "score": int(round(100 * (0.65 * 0.5 + 0.35 * yf))),
            "reason": "asks for %g+ years (your limit is %g)" % (years, cfg["max_years"]),
            "coverage": None, "have": [], "partial": [], "missing": [], "nice_missing": [],
            "flags": [], "gaps": [], "min_years": years, "n_must": 0, "rule": True}


def title_only(senior: bool) -> dict:
    """Decision for a job whose page cannot be read: only its title is known."""
    d = {"coverage": None, "have": [], "partial": [], "missing": [], "nice_missing": [], "flags": [], "gaps": [],
         "min_years": None, "n_must": 0, "rule": True}
    if senior:
        d.update(tier="rejected", score=30, reason="senior title (the job page cannot be read automatically)")
    else:
        d.update(tier="unclear", score=50, reason="only the title is known: the job page cannot be read automatically, open the link to check the requirements")
    return d
