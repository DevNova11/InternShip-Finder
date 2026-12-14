"""Stage 4: canonical dates, INR monthly stipends, canonical locations, merge duplicates.

Raw source wording is kept for the exported fields (stipend, duration, eligibility); the
normalized values sit alongside for filtering and ranking.
"""
from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone

from dateutil import parser as dateparser
from rapidfuzz import fuzz

from .models import Posting, canonical_url, source_type_of

# Approximate INR per unit. Override with e.g. FX_USD=85.1 in .env.
FX_TO_INR = {"INR": 1.0, "USD": 84.0, "EUR": 91.0, "GBP": 107.0, "SGD": 63.0, "AED": 23.0,
             "CAD": 61.0, "AUD": 55.0}
for _c in list(FX_TO_INR):
    if os.getenv(f"FX_{_c}"):
        FX_TO_INR[_c] = float(os.environ[f"FX_{_c}"])

HOURS_PER_MONTH = 160
WEEKS_PER_MONTH = 4.33

CITY_ALIASES = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "bengaluru urban": "Bengaluru",
    "gurgaon": "Gurugram", "gurugram": "Gurugram", "bombay": "Mumbai", "mumbai": "Mumbai",
    "navi mumbai": "Navi Mumbai", "madras": "Chennai", "chennai": "Chennai", "calcutta": "Kolkata",
    "kolkata": "Kolkata", "new delhi": "Delhi", "delhi": "Delhi", "delhi ncr": "Delhi NCR", "ncr": "Delhi NCR",
    "noida": "Noida", "greater noida": "Greater Noida", "hyderabad": "Hyderabad", "secunderabad": "Hyderabad",
    "pune": "Pune", "poona": "Pune", "trivandrum": "Thiruvananthapuram", "vellore": "Vellore",
    "cochin": "Kochi", "kochi": "Kochi", "ahmedabad": "Ahmedabad", "jaipur": "Jaipur", "chandigarh": "Chandigarh",
    "coimbatore": "Coimbatore", "indore": "Indore", "mysore": "Mysuru", "mysuru": "Mysuru",
    "sf": "San Francisco", "nyc": "New York", "new york city": "New York",
}
REMOTE_WORDS = re.compile(r"^(remote|work from home|wfh|anywhere|virtual|online)\b", re.I)


# ---- dates -----------------------------------------------------------------

def normalize_date(value, today: date | None = None, *, future: bool = False) -> str | None:
    """Return YYYY-MM-DD or None. Handles ISO, epoch ms, '3 days ago', 'Posted 30+ Days Ago', '12 Jan' 27'.
    `future=True` (deadlines) rolls a year-less date forward if it would land in the past."""
    today = today or date.today()
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and value > 10**11:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
    s = str(value).strip().lower()
    s = re.sub(r"^(posted|added|updated|apply by|deadline|last date( to apply)?|on|:)\s*[:\-]?\s*", "", s)
    s = re.sub(r"^(posted|on)\s+", "", s)
    if s in ("today", "just now", "now") or re.search(r"\b\d+\s*(minute|hour)s?\s+ago", s):
        return today.isoformat()
    if s == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*(day|week|month|year)s?\s+ago", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[unit] * n
        return (today - timedelta(days=days)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([t ].*)?", s):
        try:
            return dateparser.isoparse(str(value).strip()).date().isoformat()
        except ValueError:
            pass
    s = s.replace("'", " ").replace("’", " ")
    if not re.search(r"\d", s) or not re.search(r"[a-z]{3}|\d{1,2}[/.-]\d{1,2}", s):
        return None
    has_year = bool(re.search(r"\b(19|20)\d{2}\b", s) or re.search(r"\d{1,2}\s+[a-z]{3,}\.?\s+\d{2}\b", s))
    try:
        d = dateparser.parse(s, dayfirst=True, fuzzy=True, default=datetime(today.year, 1, 1)).date()
    except (ValueError, OverflowError):
        return None
    if future and not has_year and d < today - timedelta(days=30):
        d = d.replace(year=d.year + 1)
    return d.isoformat()


def normalize_deadline(value, today: date | None = None) -> str | None:
    """ISO date, 'rolling', or None (exported as 'not stated')."""
    if value and re.search(r"\brolling\b", str(value), re.I):
        return "rolling"
    return normalize_date(value, today, future=True)


# ---- stipend ---------------------------------------------------------------

_CUR = [(re.compile(r"₹|\binr\b|\brs\.?|\brupees?\b|\blpa\b|\blakhs?\b|\blacs?\b"), "INR"),
        (re.compile(r"s\$|\bsgd\b"), "SGD"), (re.compile(r"c\$|\bcad\b"), "CAD"), (re.compile(r"a\$|\baud\b"), "AUD"),
        (re.compile(r"\$|\busd\b"), "USD"), (re.compile(r"€|\beur\b"), "EUR"),
        (re.compile(r"£|\bgbp\b"), "GBP"), (re.compile(r"\baed\b"), "AED")]
_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lacs?|lpa|l\b|cr|m\b)?", re.I)


def parse_stipend(text: str | None, default_currency: str = "INR") -> tuple[int | None, int | None, bool]:
    """Return (min, max, unpaid) in INR per month. (None, None, False) when no amount is stated."""
    if not text:
        return None, None, False
    s = str(text).lower().replace("–", "-").replace("—", "-")
    if re.search(r"\bunpaid\b|\bno stipend\b|\bnot paid\b|\bwithout stipend\b", s):
        return 0, 0, True
    currency = next((c for rx, c in _CUR if rx.search(s)), default_currency)
    values: list[tuple[float, float]] = []  # (number, multiplier)
    for m in _NUM.finditer(s):
        if re.match(r"\s*(?:(?:-|to)\s*\d+(?:\.\d+)?\s*)?(months?|weeks?|days?|years?|yrs?|hours?|hrs?)\b", s[m.end():]) and \
                not re.search(r"(/|per)\s*$", s[max(0, m.start() - 6):m.start()]):
            continue  # a duration such as "3-6 months", not money
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        u = (m.group(2) or "").lower()
        mult = {"k": 1e3, "cr": 1e7, "m": 1e6}.get(u, 1e5 if u in ("lakh", "lakhs", "lac", "lacs", "lpa", "l") else 1)
        values.append((v, mult))
    values = [(v, mt) for v, mt in values if v >= 1][:2]
    if not values:
        return None, None, False
    # "15-25K": the first number borrows the second's multiplier
    if len(values) == 2 and values[0][1] == 1 and values[1][1] > 1 and values[0][0] < 1000:
        values[0] = (values[0][0], values[1][1])
    nums = [v * mt for v, mt in values]
    lo, hi = min(nums), max(nums)
    if re.search(r"/\s*(hr|hour)|per hour|hourly|an hour", s):
        factor = HOURS_PER_MONTH
    elif re.search(r"/\s*(wk|week)|per week|weekly", s):
        factor = WEEKS_PER_MONTH
    elif re.search(r"/\s*(yr|year|annum)|per (year|annum)|annual|yearly|\blpa\b|p\.a\.|\bctc\b|\byear\b", s):
        factor = 1 / 12
    else:
        factor = 1.0  # stipends are quoted per month unless stated otherwise
    rate = FX_TO_INR.get(currency, 1.0)
    return int(round(lo * factor * rate)), int(round(hi * factor * rate)), False


def parse_duration_months(text: str | None) -> float | None:
    if not text:
        return None
    s = str(text).lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)?\s*(\d+(?:\.\d+)?)?\s*(month|week)s?", s)
    if not m:
        return None
    n = float(m.group(2) or m.group(1))
    return round(n if m.group(3) == "month" else n / WEEKS_PER_MONTH, 1)


# ---- locations -------------------------------------------------------------

def normalize_locations(text: str | None) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    for part in re.split(r"\s*(?:;|\||/|\bor\b|&|\band\b|\n)\s*", str(text)):
        part = re.sub(r"^(india|usa|us|united states|uk|singapore)\s*-+\s*", "", part.strip(" .()-"), flags=re.I)
        if not part:
            continue
        if REMOTE_WORDS.search(part) or re.search(r"\bremote\b", part, re.I):
            name = "Remote"
        else:
            city = re.split(r",|\s+-{1,3}\s+", part)[0].strip()
            city = re.sub(r"\s*\((remote|hybrid|on-?site)\)\s*", "", city, flags=re.I).strip()
            city = re.sub(r"^(india|in|usa|us)\s*-+\s*", "", city, flags=re.I)
            if not city:
                continue
            name = CITY_ALIASES.get(city.lower(), city if not city.islower() else city.title())
        if name not in out:
            out.append(name)
    return out


def detect_mode(p: Posting) -> str | None:
    if p.work_mode:
        m = p.work_mode.lower().replace("_", "-")
        if "remote" in m:
            return "remote"
        if "hybrid" in m:
            return "hybrid"
        if any(w in m for w in ("on-site", "onsite", "office", "in person", "in-person")):
            return "onsite"
    loc = p.location or ""
    if re.search(r"\bhybrid\b", loc, re.I):
        return "hybrid"
    if re.search(r"\bremote\b|work from home", loc, re.I):
        return "remote"
    return None


# ---- one posting -----------------------------------------------------------

def normalize_posting(p: Posting, today: date | None = None) -> Posting:
    today = today or date.today()
    lo, hi, unpaid = parse_stipend(p.stipend)
    locs = normalize_locations(p.location)
    mode = detect_mode(p)
    if mode == "remote" and "Remote" not in locs:
        locs.append("Remote")
    deadline = normalize_deadline(p.deadline, today)
    st = p.source_type if p.source_type == "employer-linked ATS" else source_type_of(p.source_url, p.company)
    q = p.model_copy(update={
        "source_type": st,
        "role_title": " ".join(p.role_title.split()),
        "company": " ".join(p.company.split()) if p.company else None,
        "posted_iso": normalize_date(p.posted_date, today),
        "deadline": deadline,
        "locations": locs,
        "work_mode": mode,
        "stipend_inr_month": hi,
        "stipend_unpaid": unpaid,
        "duration_months": parse_duration_months(p.duration),
        "all_source_urls": list(dict.fromkeys(canonical_url(u) for u in p.all_source_urls + [p.source_url])),
    })
    if deadline and deadline != "rolling" and deadline < today.isoformat():
        q.status, q.status_detail = "closed", f"deadline {deadline} has passed"
    return q


# ---- merge -----------------------------------------------------------------

def _norm_key(s: str | None) -> str:
    s = (s or "").lower()
    s = re.sub(r"\b(pvt|private|ltd|limited|inc|llc|llp|corp|corporation|technologies|technology|labs?)\b\.?", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


TITLE_MATCH = 85  # rapidfuzz token-set ratio


def same_role(a: Posting, b: Posting) -> bool:
    """Same normalised company and fuzzy-equal title (token-set ratio >= 85). City is not part of the
    identity: the same role in several cities becomes one card listing every location."""
    if not a.company or not b.company or _norm_key(a.company) != _norm_key(b.company):
        return False
    return fuzz.token_set_ratio(_title_key(a.role_title), _title_key(b.role_title)) >= TITLE_MATCH


def _title_key(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t.lower())          # "(Bengaluru)", "[Remote]"
    t = re.sub(r"[-–—|,:]\s*(remote|hybrid|on-?site|india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|"
               r"gurugram|gurgaon|noida|chennai)\b.*$", " ", t)
    return " ".join(re.sub(r"[^a-z0-9+# ]", " ", t).split())


# Preferred source: official careers site > employer ATS > job platform
AUTHORITY = {"official career site": 3, "employer-linked ATS": 2, "job platform": 1}


def _rank_source(p: Posting) -> tuple:
    filled = sum(1 for f in (p.company, p.location, p.work_mode, p.duration, p.stipend, p.eligibility,
                             p.deadline, p.posted_date) if f)
    return (AUTHORITY[p.source_type], "llm" in p.extraction_method, filled)


def merge(postings: list[Posting]) -> list[Posting]:
    groups: list[list[Posting]] = []
    for p in postings:
        for g in groups:
            if same_role(g[0], p):
                g.append(p)
                break
        else:
            groups.append([p])
    out = []
    for group in groups:
        group.sort(key=_rank_source, reverse=True)
        base = group[0].model_copy(deep=True)
        if len(group) > 1:
            locs, urls, via, req, nice, raw_locs = [], [], [], [], [], []
            for g in group:
                locs += g.locations
                urls += g.all_source_urls
                via += g.discovered_via
                req += g.skills_required
                nice += g.skills_nice
                if g.location and g.location not in raw_locs:
                    raw_locs.append(g.location)
                for f in ("duration", "stipend", "eligibility", "deadline", "posted_date", "posted_iso", "work_mode",
                          "stipend_inr_month", "duration_months"):
                    if getattr(base, f) in (None, "") and getattr(g, f) not in (None, ""):
                        setattr(base, f, getattr(g, f))
                for k, v in g.snippets.items():
                    base.snippets.setdefault(k, v)
                base.from_target = base.from_target or g.from_target
                base.batch_years = base.batch_years or g.batch_years
            base.locations = list(dict.fromkeys(locs))
            base.location = "; ".join(raw_locs) or base.location
            base.all_source_urls = list(dict.fromkeys(urls))
            base.discovered_via = list(dict.fromkeys(via))
            base.skills_required = list(dict.fromkeys(req))
            base.skills_nice = [s for s in dict.fromkeys(nice) if s not in base.skills_required]
            if all(g.status == "closed" for g in group):
                base.status = "closed"
            elif base.status == "closed":  # another location of this role is still open
                base.status, base.status_detail = "unverified", None
        out.append(base)
    return out


def normalize_all(postings: list[Posting], today: date | None = None) -> list[Posting]:
    return merge([normalize_posting(p, today) for p in postings])
