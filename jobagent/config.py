"""Paths, settings and secrets. Everything lives inside the project folder."""
from __future__ import annotations

import json
import os
from pathlib import Path

PKG = Path(__file__).resolve().parent
BASE = PKG.parent                      # project folder
STATE = Path(os.environ.get("JOBAGENT_STATE", BASE / "state"))  # db, logs, cv, settings
ENV_FILE = BASE / ".env"
DB_FILE = STATE / "jobs.db"
LOG_FILE = STATE / "jobagent.log"
SETTINGS_FILE = STATE / "settings.json"
CV_DIR = STATE / "cv"

DEFAULTS = {
    # schedule
    "scan_minutes": 30,
    "summary_time": "12:30",          # local time of the computer
    # matching rules
    "max_years": 2,                   # jobs asking for more are rejected
    "strong_max_years": 1,
    "strong_coverage": 0.80,          # share of must-have skills needed for "strong"
    "try_coverage": 0.50,
    "try_coverage_at_max_years": 0.65,
    "allow_student_only_roles": False,
    # AI
    "ai_model": "auto",
    "ai_daily_limit": 1000000,        # most AI calls per day (in practice the dollar budget below is the limit)
    "ai_parallel": 6,                 # most postings read at the same moment (1 = one after the other)
    "ai_daily_usd": 5.0,              # stop paid AI use for the rest of the day once about this much was spent
    # US dollars per million tokens [sent, received], for providers that are paid. Free ones cost nothing.
    "ai_prices": {"gemini": [0, 0], "openrouter": [0.30, 1.70]},
    "ai_rpm": 12,                     # most AI calls per minute
    "ai_max_per_scan": 120,
    # sources
    "directory_enabled": True,
    "directory_boards_per_scan": 280,  # 13,152 boards / 48 scans a day
    "directory_max_age_days": 21,
    "himalayas_enabled": True,
    "himalayas_pages": 3,
    "details_per_company": 40,        # most job pages read per company in one scan
    "company_list_url": "https://www.shaharpolak.com/api/hiring.json",
    "company_list_refresh_days": 7,
    # messages
    "summary_max_per_section": 15,
    "fail_alert_after": 4,            # failed scans in a row before a health alert
}


def ensure_dirs() -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    CV_DIR.mkdir(parents=True, exist_ok=True)


def settings() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def save_setting(key: str, value) -> None:
    ensure_dirs()
    try:
        cur = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = {}
    cur[key] = value
    SETTINGS_FILE.write_text(json.dumps(cur, indent=2, ensure_ascii=False), encoding="utf-8")


def load_env() -> dict:
    """Read KEY=VALUE lines from .env (the real environment wins)."""
    env = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    for k in ("TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY", "CEREBRAS_API_KEY",
              "MISTRAL_API_KEY", "OPENROUTER_API_KEY"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def write_env(values: dict) -> None:
    env = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    except OSError:
        pass
    env.update(values)
    ENV_FILE.write_text("".join("%s=%s\n" % kv for kv in env.items()), encoding="utf-8")
    try:
        os.chmod(ENV_FILE, 0o600)
    except OSError:
        pass
