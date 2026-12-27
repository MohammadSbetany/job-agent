"""Text helpers and the cheap rules that run before any AI call.

Everything here works on English, Hebrew and Arabic.
"""
from __future__ import annotations

import html
import re
import unicodedata

# ---------------------------------------------------------------- basics

_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr|section)[^>]*>", re.I)


def html_to_text(s) -> str:
    if not s:
        return ""
    s = str(s)
    if "&lt;" in s and "<" not in s[:200]:
        s = html.unescape(s)             # Greenhouse double-escapes its HTML
    s = re.sub(r"<li[^>]*>", "\n- ", s, flags=re.I)
    s = _BLOCK.sub("\n", s)
    s = _TAG.sub("", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*", "\n", s)
    return s.strip()


def esc(s) -> str:
    """Escape for Telegram HTML."""
    return html.escape(str(s or ""), quote=False)


def norm(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    s = re.sub(r"[^\w\u0590-\u05ff\u0600-\u06ff]+", " ", s)
    return " ".join(s.split())


def clip(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------- location

ISRAEL_PLACES = [
    "israel", "tel aviv", "tel-aviv", "telaviv", "tlv", "jerusalem", "haifa", "herzliya", "herzeliya",
    "raanana", "ra'anana", "ra’anana", "petah tikva", "petach tikva", "petah-tikva", "petach tikwa",
    "netanya", "rehovot", "beer sheva", "be'er sheva", "beer-sheva", "be’er sheva", "beersheba",
    "ramat gan", "ramat-gan", "yokneam", "yoqneam", "hod hasharon", "hod ha'sharon", "kfar saba",
    "kfar-saba", "rosh haayin", "rosh ha'ayin", "rosh ha’ayin", "caesarea", "holon", "bnei brak",
    "givatayim", "giv'atayim", "modiin", "modi'in", "modi’in", "lod", "ashdod", "ashkelon", "nazareth",
    "kiryat gat", "migdal haemek", "ness ziona", "nes ziona", "yehud", "airport city", "or yehuda",
    "rishon lezion", "rishon le zion", "rishon letsiyon", "bat yam", "kiryat shmona", "karmiel",
    "nof hagalil", "omer", "eilat", "tirat carmel", "matam", "har hotzvim", "kiryat ono",
    "even yehuda", "shoham", "yavne", "ramat hasharon", "kfar yona", "misgav", "tefen", "afula",
    "tiberias", "hadera", "zichron yaakov", "pardes hanna", "savyon", "glil yam", "beit shemesh",
    "sderot", "dimona", "arad", "kiryat bialik", "kiryat motzkin", "nahariya", "acre", "akko",
    "ma'alot", "umm al-fahm", "sakhnin", "shefa-'amr", "shfaram", "tamra", "rahat", "taybeh", "tira",
    "kafr qasim", "baqa al-gharbiyye", "be'er yaakov", "beer yaakov", "ben gurion",
    # Hebrew
    "ישראל", "תל אביב", "תל-אביב", "ירושלים", "חיפה", "הרצליה", "רעננה", "פתח תקווה", "פתח תקוה",
    "נתניה", "רחובות", "באר שבע", "רמת גן", "יקנעם", "הוד השרון", "כפר סבא", "ראש העין", "קיסריה",
    "חולון", "בני ברק", "גבעתיים", "מודיעין", "לוד", "אשדוד", "אשקלון", "נצרת", "קריית גת",
    "מגדל העמק", "נס ציונה", "יהוד", "אור יהודה", "ראשון לציון", "בת ים", "כרמיאל", "אילת",
    "מרכז", "השרון", "השפלה", "הצפון", "הדרום", "גוש דן", "שדרות", "חדרה", "עפולה", "רהט",
    # Arabic
    "إسرائيل", "اسرائيل", "القدس", "تل أبيب", "تل ابيب", "حيفا", "الناصرة", "يافا", "بئر السبع",
    "أم الفحم", "ام الفحم", "سخنين", "شفاعمرو", "طمرة", "الطيبة", "الطيرة", "رهط", "عكا", "اللد",
    "الرملة", "كفر قاسم", "باقة الغربية", "نتانيا", "هرتسليا", "البلاد",
]
_LATIN = [p for p in ISRAEL_PLACES if p[0].isascii()]
_NONLATIN = [p for p in ISRAEL_PLACES if not p[0].isascii()]
_IL = re.compile(r"(?<![a-z])(?:%s)(?![a-z])|%s" % (
    "|".join(re.escape(p) for p in sorted(_LATIN, key=len, reverse=True)),
    "|".join(re.escape(p) for p in sorted(_NONLATIN, key=len, reverse=True))), re.I)
_REMOTE = re.compile(r"remote|anywhere|work from home|\bwfh\b|distributed|מרחוק|מהבית|عن بعد|عن بُعد|من المنزل", re.I)
_OPEN_REGION = re.compile(r"world\s?wide|global|anywhere|international|\bemea\b|middle east|\bmena\b|"
                          r"all countries|כל העולם|عالمي|أي مكان", re.I)


def is_israel(text: str, country: str = "") -> bool:
    if (country or "").strip().upper() in ("IL", "ISR", "ISRAEL"):
        return True
    return bool(_IL.search(text or ""))


def classify_location(text: str, country: str = "", remote_flag=None) -> str:
    """israel | remote (maybe open to Israel) | remote_restricted | abroad | unknown"""
    text = (text or "").strip()
    if is_israel(text, country):
        return "israel"
    remote = bool(remote_flag) or bool(_REMOTE.search(text))
    if remote:
        if _OPEN_REGION.search(text):
            return "remote"
        rest = _REMOTE.sub(" ", text)
        rest = re.sub(r"\b(hybrid|or|and|fully|full|first|friendly|based|job|position|role|only|work|"
                      r"type|option|possible|available|time)\b", " ", rest, flags=re.I)
        rest = re.sub(r"[\W_]+", " ", rest).strip()
        if not rest and not (country or "").strip():
            return "remote"              # just "Remote": the description has to say where
        return "remote_restricted"       # "Remote - US", "Remote, Poland" ...
    if not text and not country:
        return "unknown"
    return "abroad"


# ---------------------------------------------------------------- titles

_NONTECH = re.compile(
    r"\b(account executive|account manager|sales|seller|business development|bdr|sdr|marketing|"
    r"recruit\w*|talent acquisition|human resources|hr (?:manager|business|generalist|coordinator)|hrbp|"
    r"payroll|bookkeep\w*|accountant|controller|finance|financial analyst|fp&a|treasury|tax|legal|"
    r"counsel|attorney|lawyer|paralegal|office manager|receptionist|executive assistant|"
    r"administrative|admin assistant|customer success manager|customer support|customer service|"
    r"call center|content writer|copywriter|social media|brand|public relations|event\w* manager|"
    r"procurement|buyer|purchasing|logistics|warehouse|driver|production worker|operator|technician|"
    r"assembler|mechanic|electrician|facilit\w+|cleaner|chef|cook|nurse|physician|doctor|teacher|"
    r"graphic designer|interior|real estate|insurance agent|partnerships? manager|"
    r"chief \w+ officer|ceo|cfo|coo|cmo)\b"
    r"|מכירות|שיווק|גיוס|משאבי אנוש|חשב|הנהלת חשבונות|כספים|משפט|עורך דין|עו\"ד|מזכיר|שירות לקוחות|"
    r"נהג|מחסן|רכש|לוגיסטי|טכנאי|מפעיל|עובד ייצור|מנהלת משרד|רואה חשבון"
    r"|مبيعات|تسويق|توظيف|موارد بشرية|محاسب|مالية|قانوني|محامي|سكرتير|خدمة العملاء|سائق|مخزن|مشتريات",
    re.I)
_NONTECH_DEPT = re.compile(
    r"^(sales|marketing|finance|legal|people|hr|human resources|g&a|general and administrative|"
    r"customer success|customer support|business development|operations|accounting|talent|"
    r"workplace|facilities|revenue|partnerships|s&m)\b", re.I)
_TECH_STRONG = re.compile(
    r"software|developer|engineer|programmer|\bswe\b|\bsde\b|\br&d\b|backend|back-end|back end|"
    r"frontend|front-end|front end|full.?stack|android|\bios\b|\bai\b|\bml\b|machine learning|"
    r"deep learning|\bllm\b|genai|\bnlp\b|computer vision|data scien|algorithm|devops|\bsre\b|"
    r"\bqa\b|quality assurance|embedded|firmware|python|\bjava\b|javascript|node\.?js|react|"
    r"מפתח|מתכנת|מהנדס|תוכנה|פיתוח|בודק|אלגוריתמ|סייבר|אוטומציה|ג'וניור|ג׳וניור"
    r"|مطور|مبرمج|مهندس|برمجيات|برمجة|ذكاء اصطناعي|تطوير", re.I)
_TECH_WEAK = re.compile(
    r"\bweb\b|mobile|data|cloud|automation|\btest|cyber|security|researcher|analyst|architect|"
    r"solutions|technical|integration|implementation|\bit\b|system|network|database|\bbi\b|"
    r"דאטה|מערכות מידע|אנליסט|תשתיות|بيانات|أنظمة|شبكات", re.I)
_SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|leader|manager|head of|director|vp|vice president|"
    r"architect|expert|distinguished|fellow|chief|team lead|tech lead|group lead)\b"
    r"|בכיר|ראש צוות|מנהל|ראש תחום|ארכיטקט|סמנכ\"ל|מוביל"
    r"|كبير|أول|رئيس|مدير|قائد", re.I)
_ENTRY = re.compile(
    r"\b(junior|jr\.?|entry.level|graduate|new grad|intern|internship|student|trainee|associate|"
    r"no experience|early career)\b|ג'וניור|ג׳וניור|מתחיל|ללא ניסיון|סטודנט|בוגר|התמחות"
    r"|مبتدئ|خريج|حديث التخرج|بدون خبرة|متدرب|تدريب", re.I)


def title_class(title: str, dept: str = "") -> str:
    """nontech | tech | other (unusual title: let the requirements decide)"""
    t = title or ""
    if _TECH_STRONG.search(t):
        return "tech"
    if _NONTECH.search(t):
        return "nontech"
    if _TECH_WEAK.search(t):
        return "tech"
    if _NONTECH_DEPT.search((dept or "").strip()):
        return "nontech"
    return "other"


def strong_tech_title(title: str) -> bool:
    """Stricter test used for the huge open directory."""
    t = title or ""
    return bool(_TECH_STRONG.search(t)) and not _NONTECH.search(t)


def senior_title(title: str) -> bool:
    return bool(_SENIOR.search(title or "")) and not _ENTRY.search(title or "")


def entry_title(title: str) -> bool:
    return bool(_ENTRY.search(title or ""))


# ---------------------------------------------------------------- years of experience

_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10}
_NUM = r"(\d{1,2}(?:\.\d)?|one|two|three|four|five|six|seven|eight|nine|ten)"
_EN_YEARS = re.compile(
    r"(?<![\w.])" + _NUM + r"\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*" + _NUM +
    r"\s*\+?\s*)?(?:years?|yrs?)\b(?!\s*(?:old|ago))", re.I)
_EN_AFTER = re.compile(r"experience|exp\b|background|hands.on|working|in (?:a|an|the|software|"
                       r"develop|program|engineer)|as an?\b|develop|programming|engineering", re.I)
_EN_BEFORE = re.compile(r"experience|minimum|at least|min\.", re.I)
_EN_NOISE = re.compile(r"\b(?:our|company|founded|established|customers|history)\b|\bwe (?:have|bring|offer)\b", re.I)
_HE_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|עד)\s*(\d{1,2})\s*\+?\s*)?(?:שנות|שנים|שנה)")
_HE_WORD = re.compile(r"(שנתיים|שלוש שנים|שלוש שנות|ארבע שנים|ארבע שנות|חמש שנים|חמש שנות|שנה אחת|"
                      r"שנת ניסיון|שנה של ניסיון)")
_HE_MAP = {"שנתיים": 2, "שלוש שנים": 3, "שלוש שנות": 3, "ארבע שנים": 4, "ארבע שנות": 4,
           "חמש שנים": 5, "חמש שנות": 5, "שנה אחת": 1, "שנת ניסיון": 1, "שנה של ניסיון": 1}
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
_AR_YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|إلى|الى)\s*(\d{1,2})\s*)?(?:سنوات|سنين|سنة|أعوام|اعوام|عام)")
_AR_WORD = re.compile(r"(سنتين|سنتان|عامين|عامان|ثلاث سنوات|أربع سنوات|اربع سنوات|خمس سنوات|سنة واحدة|عام واحد)")
_AR_MAP = {"سنتين": 2, "سنتان": 2, "عامين": 2, "عامان": 2, "ثلاث سنوات": 3, "أربع سنوات": 4,
           "اربع سنوات": 4, "خمس سنوات": 5, "سنة واحدة": 1, "عام واحد": 1}
_HE_CTX = re.compile(r"ניסיון|נסיון|ותק")
_AR_CTX = re.compile(r"خبرة|خبره")


def _n(x):
    x = (x or "").lower()
    return float(_WORDS[x]) if x in _WORDS else float(x)


def years_mentions(text: str) -> list:
    """Lower bound of every 'N years of experience' statement found, in any of the 3 languages."""
    text = (text or "").translate(_AR_DIGITS)
    out = []
    for m in _EN_YEARS.finditer(text):
        before = text[max(0, m.start() - 45): m.start()]
        after = text[m.end(): m.end() + 45]
        if not (_EN_AFTER.search(after) or _EN_BEFORE.search(before[-30:])):
            continue
        if _EN_NOISE.search(before[-35:]):
            continue                      # "our 20 years of experience in the market"
        lo = _n(m.group(1))
        if lo <= 20:
            out.append(lo)
    for m in _HE_YEARS.finditer(text):
        if _HE_CTX.search(text[max(0, m.start() - 50): m.end() + 50]):
            out.append(float(m.group(1)))
    for m in _HE_WORD.finditer(text):
        if _HE_CTX.search(text[max(0, m.start() - 50): m.end() + 50]):
            out.append(float(_HE_MAP[m.group(1)]))
    for m in _AR_YEARS.finditer(text):
        if _AR_CTX.search(text[max(0, m.start() - 50): m.end() + 50]):
            out.append(float(m.group(1)))
    for m in _AR_WORD.finditer(text):
        if _AR_CTX.search(text[max(0, m.start() - 50): m.end() + 50]):
            out.append(float(_AR_MAP[m.group(1)]))
    return out


def rule_min_years(text: str):
    """The smallest experience figure in the text, or None when no figure is stated."""
    m = years_mentions(text)
    return min(m) if m else None
