# Job agent

A personal job-alert tool that runs on your Mac and talks to you on Telegram.

Every 30 minutes it reads company career pages and a few public job feeds. It matches each job to your
profile by its **requirements and years of experience**, not by its title, in English, Hebrew and Arabic.

- 🔔 **Strong match** → a Telegram message at once, at any hour
- 📋 **Every day at 12:30** → one summary of the last 24 hours: worth a try, years not stated, and rejected
  jobs with the reason
- 💬 **You control it from the chat**: paste a job to score it, change your profile, add companies

It needs Python 3.9 or newer and nothing else. There are no packages to install.

**Contents:** [Quick start](#quick-start) · [Telegram commands](#telegram-commands) ·
[Terminal commands](#terminal-commands) · [How a job is decided](#how-a-job-is-decided) ·
[AI providers](#ai-providers) · [Where jobs come from](#where-jobs-come-from) ·
[Background service](#background-service) · [Settings](#settings) · [Files](#files) ·
[Privacy and rules](#privacy-and-rules) · [When something is wrong](#when-something-is-wrong)

---

## Quick start

Open **Terminal**, go to the project folder and run setup:

```bash
cd ~/"GitHub Projects/job-agent"
python3 -m jobagent setup
```

Setup asks for two things and checks each one:

1. **A Telegram bot.** In Telegram, message `@BotFather`, send `/newbot` and paste the token it gives you.
   Then press START on your new bot, so the agent knows where to write.
2. **A Google Gemini API key** from <https://aistudio.google.com/apikey>. The free tier works.

Then it imports the companies and starts in the background. To add more free AI providers afterwards:

```bash
python3 -m jobagent keys
```

Keys are typed into Terminal with hidden input and saved only in the `.env` file in this folder.
Never paste a key into a chat.

---

## Telegram commands

| You send | What happens |
|---|---|
| A pasted job description (or `/job <text>`) | Scored with the same rules, with a verdict |
| `add Docker, I used it in my project` / `remove PHP` | Asks to confirm, updates your profile, re-checks recent jobs |
| A CV file (PDF or Word) | Shows what would change, saves only after you press Save |
| `/status` | Is everything working: companies, waiting jobs, AI use per provider, paid spend |
| `/scan` | Check all sources now |
| `/summary` | Send the daily summary now |
| `/links` | Every place to look for jobs, in one list |
| `/companies`, `/companies wiz`, `/companies all` | The companies being watched |
| `/add <link> [name]` | Watch another company's careers page |
| `/remove <name>` | Stop watching a company |
| `/profile`, `/undo`, `/cv` | Your profile, reverse the last change, get your CV file back |
| `/not_included` (also `/job-list-not-included`) | Sites and companies the agent cannot read, with links and the reason |
| `/todo` | Sources still being connected |
| `/help` | The short version of this table |

Every job message shows the company, location, the date the job was posted, the reason for the verdict
and the link.

---

## Terminal commands

Run these from the project folder.

| Command | What it does |
|---|---|
| `python3 -m jobagent setup` | Connect Telegram and the Google key, import companies, start in the background |
| `python3 -m jobagent install` | Start (or restart) the background service. **Run this after any code change.** Add `--keep-awake` to stop the Mac sleeping while plugged in |
| `python3 -m jobagent uninstall` | Stop the background service. Your data stays |
| `python3 -m jobagent run` | Run in this window instead of the background (Ctrl+C stops it) |
| `python3 -m jobagent status` | What is in the database |
| `python3 -m jobagent doctor` | Check the network, Telegram, the AI key and the main sources |
| `python3 -m jobagent keys` | Add AI providers and test how each one reads jobs |
| `python3 -m jobagent keys --test-only` | Test the providers again without asking for keys |
| `python3 -m jobagent scan` | One scan now, then exit (`--no-ai` only collects) |
| `python3 -m jobagent summary` | Send the daily summary now |
| `python3 -m jobagent score FILE` | Score a job description from a text file. Prints only, sends nothing |
| `python3 -m jobagent connect [name]` | Try every way to connect the companies that are not read yet |
| `python3 -m jobagent probe` | Survey the companies that are not connected (writes `state/probe/`) |
| `python3 -m unittest discover -s tests` | Run the 27 automated tests (they use no network) |

Useful one-liners:

```bash
tail -f state/jobagent.log            # watch what the agent is doing
launchctl list | grep jobagent        # is the background service running?
cat state/settings.json               # your own settings
```

---

## How a job is decided

1. **Cheap rules first, no AI.** A job is skipped and only counted when it is outside Israel (and not
   remote), clearly not a software job, or a duplicate of one seen in the last 45 days. A posting that
   plainly asks for more years than your limit is rejected by rule.
2. **The AI reads the rest.** It extracts the required years, must-have and nice-to-have skills, degree,
   languages, location and security clearance, and compares each skill with your profile.
   **It does not decide.**
3. **Fixed rules decide** (`jobagent/match.py`):

| Result | Rule | Where you see it |
|---|---|---|
| 🟢 Strong match | 0–1 years (or stated as junior/graduate) and at least 80% of the must-have skills | Message at once |
| 🟡 Worth a try | 0–1 years with 50%+ of the skills, or up to 2 years with 65%+ | Daily summary |
| ⚪ Years not stated | No number in the posting, 50%+ of the skills | Daily summary |
| 🔴 Rejected | More than 2 years, most key skills missing, MSc/PhD required, students only, a required language you do not have, senior role, or not open to Israel | Daily summary, with the reason |
| Not a software job | The AI says it is not a software role | Only counted |

Details:

- A skill you have counts as 1, a skill you partly have counts as half.
- A range uses its lower number: "2–4 years" counts as 2.
- "Advantage" items never reject a job.
- **Warnings, not rejections:** security clearance and "fluent English" are shown on the message.
- A remote job is never "strong" until the posting clearly includes Israel.
- The first time a company is read, strong matches among its older open jobs arrive grouped in one message
  instead of one each.
- When a job page cannot be read, the job is judged by its title only and marked that way.

Your profile is built from your CV. Phone, email and address are removed before anything goes to an AI.

---

## AI providers

The agent can use several AI providers. Each one has its own free limit, so they add up.

| Order | Provider | Model in use (Dec 2026) | Cost | Notes |
|---|---|---|---|---|
| 1 | NVIDIA | `qwen/qwen4-35b-a3b` | Free | Reads two postings at a time |
| 2 | Groq | `qwen/qwen3.8-27b` | Free | Counts tokens: about 8,000 a minute and 200,000 a day, so long postings go to the others |
| 3 | Google | `gemini-3.1-flash-lite` | Free | About 500 requests a day; the day resets around 10:00 Israel time |
| 4 | Cerebras | `gpt-oss-120b` | Free trial | About 5 requests a minute |
| – | Mistral | – | – | Off: its free plan has no API access (code 2314) |
| last | OpenRouter | `google/gemini-3.1-flash-lite` | **Paid** (about $0.0015 a job) | Used only when no free provider can read |

The limits above are what the providers reported in December 2026. They change them without notice.

How the agent uses them:

- **Side by side.** Each free provider reads its own postings at the same moment. The order only decides
  who takes over when one stops.
- **Resting.** A provider that reports its limit is left alone for as long as it asks, or for 1 minute,
  then 10 minutes, 30 minutes, 2 hours and 6 hours if it keeps refusing. One success resets this.
- **Paid last.** OpenRouter is used only when every free provider is resting. The readers first wait up to
  about 90 seconds for a free one.
- **Daily budget.** Paid use stops for the day at `ai_daily_usd` (default $5) and you get a Telegram
  message. Free providers are not affected by the budget.
- **Reading test.** `python3 -m jobagent keys` has each provider read 10 jobs that were already decided.
  A provider is switched on only if it answers properly on all but one and reaches the same decision on
  at least 70%. Results are saved in `state/ai-test.json`.
- **Who read what.** Every scored job records the provider and model that read it. `/status` shows the
  count per provider for today.

---

## Where jobs come from

**Companies (268 on the list; 240 read, on 27 December 2026).** The list is Shahar Polak's "who is hiring"
plus companies added by hand. Each company is read through its own public job feed:

| Reader | Companies | Reader | Companies |
|---|---|---|---|
| Comeet | 94 | BambooHR | 4 |
| Greenhouse | 44 | SmartRecruiters | 2 |
| Careers page read by the AI | 43 | Rippling | 2 |
| Ashby | 18 | Phenom | 2 |
| Workday | 7 | Oracle | 2 |
| JSON feeds (Elbit, IAI, Ness, Priority, Civil Service, HUJI Career) | 6 | Google XML feed, Workable, Recruitee, Amazon, Unity, Startup Jobs | 1 each |
| Lever | 5 | | |
| Eightfold (NVIDIA, Microsoft, Applied Materials, Autodesk, HP) | 5 | | |

**Other sources**

- **An open directory** of about 12,900 Greenhouse, Lever and Ashby job boards. The agent visits 280 of
  them every scan, so each board is seen about once a day. Only software jobs in Israel or remote, posted
  in the last 21 days.
- **Himalayas**: remote jobs open to people in Israel.
- **Startup Jobs**, **HUJI Career** and the **Civil Service** job feed.

**Companies that are not connected yet.** The agent tries them again by itself. A company moves to
`/not_included` only after every known way of reading it failed on four separate days. Today 16 are final
and the rest are still being tried.

**Sites the agent does not read, and why**

| Site | Reason |
|---|---|
| LinkedIn, Indeed, HireMe | Their terms forbid bots. Indeed and HireMe have an official connection that works only inside an AI assistant with your own sign-in |
| Glassdoor | Blocks automated readers |
| Drushim | Its terms forbid collecting jobs with automated software |
| AllJobs | Shows a browser check to automated readers on every page |

Use those sites' own alerts and paste any job that looks good into the bot. `/links` keeps all the links
in one place.

---

## Background service

- The agent runs as a macOS background service named `com.jobagent.agent`. It **starts by itself when
  you log in** and restarts itself if it stops.
- You only need `python3 -m jobagent install` again after the code changes.
- **Schedule:** a scan every 30 minutes, around the clock. Waiting jobs are read continuously, also
  while a scan is running. The summary goes out at 12:30.
- **Sleep:** while the Mac is asleep or off, nothing runs. When it wakes, the agent catches up by itself,
  and a summary missed during sleep is sent then. `install --keep-awake` keeps the Mac awake while it is
  plugged in.
- Only one copy can run at a time (`state/run.lock`).
- Service definition: `~/Library/LaunchAgents/com.jobagent.agent.plist`

---

## Settings

Your own settings live in `state/settings.json`. Anything not listed there uses the default.
Changes take effect within a minute; no restart is needed.

| Setting | Default | Meaning |
|---|---|---|
| `scan_minutes` | `30` | Minutes between scans |
| `summary_time` | `"12:30"` | Time of the daily summary (the Mac's local time) |
| `max_years` | `2` | Jobs asking for more years are rejected |
| `strong_max_years` | `1` | Most years for a "strong" match |
| `strong_coverage` | `0.80` | Share of must-have skills needed for "strong" |
| `try_coverage` | `0.50` | Share needed for "worth a try" |
| `try_coverage_at_max_years` | `0.65` | Share needed when the job asks for more than 1 year |
| `allow_student_only_roles` | `false` | Accept jobs that are for current students only |
| `ai_order` | – | Your own provider order, e.g. `["nvidia", "groq", "gemini", "cerebras", "openrouter"]` |
| `ai_models` | – | Fix a model for a provider, e.g. `{"groq": "qwen/qwen3.8-27b"}` |
| `ai_parallel` | `6` | Most postings read at the same moment. `1` = strictly one after the other |
| `ai_daily_usd` | `5.0` | Daily budget for paid providers, in US dollars |
| `ai_prices` | – | US dollars per million tokens `[sent, received]` for paid providers |
| `ai_daily_limit` | `1000000` | Most AI calls a day (in practice the dollar budget is the limit) |
| `directory_enabled`, `himalayas_enabled` | `true` | Switch those two sources on or off |
| `directory_max_age_days` | `21` | Oldest posting taken from the open directory |
| `details_per_company` | `40` | Most job pages read per company in one scan |

Current file on this Mac:

```json
{
  "ai_daily_limit": 1000000,
  "ai_models": { "groq": "qwen/qwen3.8-27b" }
}
```

---

## Files

```
job-agent/
├── .env                  keys (Telegram, AI providers). Never share or publish this file
├── README.md
├── jobagent/             the program (about 6,400 lines, standard library only)
│   ├── __main__.py       terminal commands
│   ├── service.py        background service, schedule, the scan and reading threads
│   ├── scan.py           collects jobs, cheap rules, hands postings to the AI
│   ├── sources.py        one reader per kind of job feed
│   ├── pages.py          reads a plain careers page with the AI
│   ├── connect.py        tries every way to connect a company; the not-included reasons
│   ├── probe.py          surveys companies that are not connected
│   ├── ai.py             AI providers, limits, order, budget
│   ├── aitest.py         the `keys` command and the reading test
│   ├── match.py          the fixed decision rules
│   ├── text.py           location, title and years rules in English, Hebrew and Arabic
│   ├── profile.py        your profile, built from the CV; changes and undo
│   ├── bot.py            Telegram commands
│   ├── notify.py         the messages: strong match, summary, lists
│   ├── telegram.py       Telegram connection
│   ├── net.py            web requests, robots.txt rules
│   ├── store.py          the database
│   ├── config.py         settings and keys
│   └── data/             the board directory and your first CV file
├── tests/                27 automated tests with a simulated internet
└── state/                everything the agent remembers
    ├── jobs.db           every job seen, companies, counters
    ├── settings.json     your settings
    ├── jobagent.log      what the agent did
    ├── service.log       start-up errors of the background service
    ├── cv/               CV files you sent
    ├── ai-test.json      last reading test of the AI providers
    ├── connect-report.json   last result of `connect`
    └── probe/            last result of `probe`
```

To move the agent to another computer, copy the whole folder including `.env` and `state/`, then run
`python3 -m jobagent install` there.

---

## Privacy and rules

- **Keys** stay in `.env` on this Mac. They are typed with hidden input and never shown again.
- **Your contact details** (phone, email, address) are never sent to any AI. Only the profile is.
- **Polite reading:** only official or public job feeds, an honest name
  (`jobagent/1.0 (personal job alerts; one user)`), and each site's `robots.txt` is respected. The one
  documented exception is SmartRecruiters' public Posting API, which its own documentation offers without
  sign-in.
- **No bypassing:** bot checks and CAPTCHAs are never worked around. A site that shows one is not read.
- **Before publishing this folder** (for example on GitHub): `.env` and `state/` are already excluded by
  `.gitignore`, and so is the CV file in `jobagent/data/`. Check that before the first push.
- **Folder location:** keep the folder outside Documents, Desktop and Downloads. macOS can block
  background programs there.

---

## When something is wrong

| What you see | What to do |
|---|---|
| No messages at all | Send `/status` to the bot. If it does not answer: `launchctl list \| grep jobagent`, then `python3 -m jobagent install` |
| The bot answers but no jobs arrive | `/status` shows how many jobs wait and which providers are resting. Then `tail -n 50 state/jobagent.log` |
| "The AI key is not working" | `python3 -m jobagent setup` for Google, `python3 -m jobagent keys` for the others |
| A provider shows "resting" | It reached its free limit. The others keep reading; it comes back by itself |
| "Today's AI budget is used up" | Paid use stops until tomorrow. Free providers go on. Raise `ai_daily_usd` if you want |
| A provider is "left off" after `keys` | It failed the reading test, or its plan has no API access. The line says which |
| A company is not read | `/todo` lists the ones still being tried; `/not_included` lists the final ones with the reason |
| Something else | `python3 -m jobagent doctor` checks each part and says which one fails |

---

## Credits

- Company list: [Shahar Polak](https://www.shaharpolak.com/who-is-hiring), free to use with attribution.
- Board directory: employer registry by the [career-ops](https://github.com/career-ops-hq/career-ops)
  contributors, CC BY 4.0.
- Remote jobs: [Himalayas](https://himalayas.app). Their links are used unchanged.
