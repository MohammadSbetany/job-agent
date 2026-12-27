"""`python3 -m jobagent keys` — add the extra AI providers and check that each one reads job postings well.

For every provider: ask for its key (typed hidden, stored only in .env), list its models, try the most
promising ones on jobs that were already read, and switch the provider on only if its answers lead to
the same decisions as before."""
from __future__ import annotations

import getpass
import json
import re
import time

from . import ai, config, match, net, profile, store

REPORT = config.STATE / "ai-test.json"
NOT_CHAT = re.compile(r"whisper|tts|embed|guard|rerank|vision|image|audio|speech|ocr|moderat|safeguard|compound|"
                      r"codestral|code|research|transcri|voxtral|pixtral|-1b|-3b|-8b|nano|tiny|draw|video|sdxl|flux|"
                      r"clip|bge|e5-|parakeet|riva|cosmos|usdcode|vila|deplot|kosmos|nv-|nemoretriever|:free$", re.I)
NEAR = {("strong", "try"), ("try", "unclear"), ("strong", "unclear"), ("rejected", "irrelevant")}


def models_of(name: str) -> list:
    p = ai.PROVIDERS[name]
    key = config.load_env().get(p["env"], "")
    status, body = net.fetch(p["base"] + "/models", headers={"Authorization": "Bearer " + key}, timeout=40, retries=1)
    if status in (401, 403):
        raise ai.AIAuth("the key was rejected (HTTP %s)" % status)
    if status != 200:
        raise ai.AIError("could not list the models (HTTP %s)" % status)
    data = json.loads(body.decode("utf-8", "replace"))
    rows = data.get("data") if isinstance(data, dict) else data
    return [str(m.get("id")) for m in (rows or []) if isinstance(m, dict) and m.get("id")]


def candidates(name: str, ids: list, most: int = 3) -> list:
    """The models worth trying, best guess first: the provider's known good ones, then big general models."""
    pool = [i for i in ids if not NOT_CHAT.search(i)] if name != "openrouter" else list(ids)
    picked = []
    for rx in ai.PROVIDERS[name]["prefer"]:
        for i in sorted(pool, key=len):
            if re.search(rx, i, re.I) and i not in picked:
                picked.append(i)
                break
    if name == "openrouter":
        return picked[:1]                        # a paid model: exactly the one named, nothing else

    def worth(i):
        s = 0
        s += 5 if re.search(r"70b|72b|90b|120b|235b|405b", i) else 0
        s += 4 if "large" in i else 3 if re.search(r"medium|small", i) else 0
        s += 2 if re.search(r"llama|qwen|nemotron|mistral|gpt-oss|kimi|deepseek|gemma", i, re.I) else 0
        s -= 2 if re.search(r"preview|beta|exp|instruct", i, re.I) else 0
        return s
    for i in sorted(pool, key=lambda i: (-worth(i), len(i))):
        if i not in picked and worth(i) >= 5:
            picked.append(i)
    return picked[:most]


def sample(per_tier: int = 2) -> list:
    """Jobs the AI has already read: up to two for every kind of result, one of them in Hebrew or Arabic if there is one."""
    out = []
    for tier in ("strong", "try", "unclear", "rejected", "irrelevant"):
        rows = store.db().execute(
            "SELECT * FROM jobs WHERE decided_by='ai' AND tier=? AND analysis IS NOT NULL AND length(description) > 500 "
            "ORDER BY scored_at DESC LIMIT 80", (tier,)).fetchall()
        local = [r for r in rows if re.search(r"[\u0590-\u05FF\u0600-\u06FF]", r["description"] or "")]
        other = [r for r in rows if r not in local]
        picked = (local[:1] + other)[:per_tier] if local else other[:per_tier]
        if len(picked) < per_tier:
            picked += [r for r in local[1:] if r not in picked][:per_tier - len(picked)]
        out += picked
    return out


def _user_prompt(ptext: str, row) -> str:
    job = dict(row)
    return ("CANDIDATE PROFILE\n%s\n\nJOB POSTING\nTitle: %s\nCompany: %s\nLocation given by the source: %s\n"
            "Department: %s\n\n%s" % (ptext, job.get("title") or "(not given)", job.get("company") or "(not given)",
                                      job.get("location") or "(not given)", job.get("dept") or "-",
                                      (job.get("description") or "")[:9000]))


def grade(name: str, model: str, rows: list, ptext: str, cfg: dict) -> dict:
    """Read the sample with one model and compare the resulting decisions with the stored ones."""
    out = {"model": model, "jobs": [], "valid": 0, "agree": 0.0, "errors": [], "skipped": 0}
    for row in rows:
        want = row["tier"]
        if not ai._fits(name, ai._tokens(ai.ANALYZE_SYSTEM) + ai._tokens(_user_prompt(ptext, row)), 4096):
            out["skipped"] += 1                  # longer than this provider takes: the others read such postings
            continue
        try:
            a = None
            for wait in (0, 35, 65):             # limits counted per minute: wait and ask again
                if wait:
                    time.sleep(wait)
                try:
                    a = ai._openai_call(name, ai.ANALYZE_SYSTEM, _user_prompt(ptext, row), model=model)
                    break
                except ai.AICredits:
                    raise
                except ai.AIQuota:
                    if wait == 65:
                        raise
            got = match.decide(a, cfg, row["loc_class"] or "", israel_ok=(row["loc_class"] == "remote_ok"))["tier"]
            out["valid"] += 1
            out["agree"] += 1.0 if got == want else 0.5 if (got, want) in NEAR or (want, got) in NEAR else 0.0
            out["jobs"].append({"title": (row["title"] or "")[:50], "before": want, "now": got,
                                "years": a.get("min_years"), "software": a.get("is_software_role")})
        except ai.AITooBig:
            out["skipped"] += 1
        except ai.AIQuota as e:
            out["errors"].append(str(e)[:120])
            break                                # its limit is reached: no point in asking more now
        except Exception as e:                   # noqa: BLE001
            out["errors"].append(("%s: %s" % (type(e).__name__, net.redact(str(e))))[:160])
            if len(out["errors"]) >= 3:
                break
    n = len(rows) - out["skipped"]
    out["score"] = round(out["agree"] / n, 2) if n > 0 else 0.0
    out["passed"] = n > 0 and out["valid"] >= max(1, n - 1) and out["score"] >= 0.70
    return out


def check(name: str, rows: list, ptext: str, cfg: dict, say=print) -> dict:
    p = ai.PROVIDERS[name]
    res = {"provider": name, "ok": False, "tried": []}
    earlier = store.kv_get("ai_ok:" + name) or {}
    try:
        ids = models_of(name)
    except Exception as e:                       # noqa: BLE001
        res["error"] = net.redact(str(e))[:160]
        say("  %-10s ✗ %s" % (p["label"], res["error"]))
        return res
    res["models_listed"] = len(ids)
    res["candidates"] = candidates(name, ids)
    if not res["candidates"]:
        res["error"] = "no suitable model in its list"
        res["some_models"] = ids[:40]
        say("  %-10s ✗ %s" % (p["label"], res["error"]))
        return res
    best = None
    for model in res["candidates"]:
        first = grade(name, model, rows[:3], ptext, cfg)        # a quick look before the full sample
        if first["valid"] + first["skipped"] >= 2 and not first["errors"][1:] and len(rows) > 3:
            rest = grade(name, model, rows[3:], ptext, cfg)
            g = {"model": model, "jobs": first["jobs"] + rest["jobs"], "valid": first["valid"] + rest["valid"],
                 "agree": first["agree"] + rest["agree"], "errors": first["errors"] + rest["errors"],
                 "skipped": first["skipped"] + rest["skipped"]}
            n = len(rows) - g["skipped"]         # postings too long for this provider are not held against it
            g["score"] = round(g["agree"] / n, 2) if n > 0 else 0.0
            g["passed"] = n >= (len(rows) + 1) // 2 and g["valid"] >= n - 1 and g["score"] >= 0.70
        else:
            g = first
            g["passed"] = g["passed"] and len(rows) <= 3
        res["tried"].append(g)
        if g["passed"] and (best is None or g["score"] > best["score"]):
            best = g
            if g["score"] >= 0.85:
                break                            # good enough: no need to spend calls on the other models
    if best:
        conf = store.kv_get("ai_ok:" + name) or {}
        store.kv_set("ai_ok:" + name, {"model": best["model"], "score": best["score"], "at": store.now(),
                                       "json": conf.get("json", True) if conf.get("model") == best["model"] else True})
        store.kv_set("ai_rest:" + name, None)
        res.update(ok=True, model=best["model"], score=best["score"])
        say("  %-10s ✓ on  · model %s · same decision on %d%% of the test jobs" % (p["label"], best["model"], round(best["score"] * 100)))
    else:
        why = "; ".join(sorted({e for g in res["tried"] for e in g["errors"]}))[:140] or \
            "its answers led to different decisions (best: %d%% the same)" % round(100 * max([g.get("score", 0) for g in res["tried"]] or [0]))
        res["error"] = why
        limited = any("limit is reached" in e for g in res["tried"] for e in g["errors"])
        if earlier.get("model") and limited:     # it passed before and is only out of allowance right now: keep it
            res.update(ok=True, model=earlier["model"], kept=True)
            say("  %-10s ✓ kept on · it passed earlier; its limit is reached right now, so it could not be retested" % p["label"])
        else:
            store.kv_set("ai_ok:" + name, None)
            say("  %-10s ✗ left off · %s" % (p["label"], why))
    return res


def run(ask: bool = True) -> None:
    config.ensure_dirs()
    env = config.load_env()
    if ask:
        print("Extra AI providers. For each one, paste its key and press Enter (nothing is shown while you paste).")
        print("Press Enter alone to skip a provider or keep the key that is already saved.\n")
        for name in ai.ORDER:
            if name == "gemini":
                continue
            p = ai.PROVIDERS[name]
            have = bool(env.get(p["env"]))
            print("%s — get a key at %s%s" % (p["label"], p["keys_url"], "   (a key is already saved)" if have else ""))
            try:
                key = getpass.getpass("  %s key: " % p["label"]).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if key:
                config.write_env({p["env"]: key})
        env = config.load_env()
    names = [n for n in ai.ORDER if n != "gemini" and env.get(ai.PROVIDERS[n]["env"])]
    if not names:
        print("No extra keys are saved yet, so nothing was tested.")
        return
    rows = sample()
    if len(rows) < 4:
        print("Not enough jobs have been read yet to test with. Run this again tomorrow.")
        return
    print("\nTesting each provider on %d jobs that were already read (a few minutes)…" % len(rows))
    cfg, ptext = config.settings(), profile.to_prompt(profile.current())
    results = [check(n, rows, ptext, cfg) for n in names]
    REPORT.write_text(json.dumps({"at": int(time.time()), "sample": [{"title": r["title"], "tier": r["tier"]} for r in rows],
                                  "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    on = [ai.label(n) for n in ai.chain()]
    print("\nOrder the agent will use: %s" % " → ".join(on))
    print("Report for Claude: %s" % REPORT)
    print("Now restart the agent:  python3 -m jobagent install")
