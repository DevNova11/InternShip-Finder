"""Is this posting an internship? Every decision carries a stated reason.

keep  : internship wording in the title; or the description says the role itself is an internship /
        trainee / apprenticeship; or a stated duration of 12 months or less.
drop  : full-time + >= 1 year of experience required + no internship wording; or a full-time role that only
        mentions interns (manages / mentors / hires them).
ambiguous -> LLM tiebreak with a reason; without an LLM the posting is kept and flagged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

INTERN_WORDS = (r"intern|internship|trainee|apprentice(?:ship)?|co-?op|working student|summer analyst|"
                r"summer associate|industrial training|industrial placement|placement year|"
                r"graduate engineer trainee|graduate trainee|stagiaire|practicante")
TITLE_RE = re.compile(rf"\b({INTERN_WORDS}|summer 20\d\d)\b", re.I)
TITLE_NOT_RE = re.compile(
    r"\b(intern(ship)?s?\s+(program\s+)?(manager|coordinator|recruiter|director|specialist|supervisor|partner|mentor)"
    r"|(manager|coordinator|recruiter|director|head|lead)\s*(,|of|for|-)\s*(the\s+)?"
    r"(university\s+|campus\s+|early careers?\s+|student\s+)?intern(ship)?s?\b)", re.I)
# description says the role itself is an internship
SELF_RE = re.compile(
    rf"\b(this|the|our|a|an|paid|unpaid|summer|winter|\d+[- ](week|month))\s+({INTERN_WORDS})\b|"
    rf"\bas an? ({INTERN_WORDS})\b|\b({INTERN_WORDS}) (duration|period|stipend|program(me)?)\b|"
    r"\bemployment type:?\s*internship\b", re.I)
# description merely mentions interns
MENTION_RE = re.compile(r"\b(mentor|manage|supervis|hire|hiring|lead|coach|onboard)\w*\s+(\w+\s+){0,2}interns?\b", re.I)
FULLTIME_RE = re.compile(r"\b(full[- ]time|permanent|regular employee)\b", re.I)
YOE_RE = re.compile(r"\b(\d+)\s*\+?\s*(?:-\s*\d+\s*)?(?:years?|yrs?)\b[^.\n]{0,30}\b(experience|exp)\b", re.I)


@dataclass
class Verdict:
    keep: bool
    reason: str
    ambiguous: bool = False


def years_required(text: str) -> int | None:
    m = YOE_RE.search(text or "")
    return int(m.group(1)) if m else None


def is_intern_title(title: str | None) -> bool:
    return bool(title and TITLE_RE.search(title) and not TITLE_NOT_RE.search(title))


def classify(title: str, description: str | None = None, duration_months: float | None = None) -> Verdict:
    text = description or ""
    if TITLE_NOT_RE.search(title or ""):
        return Verdict(False, "title is a role that manages or recruits interns")
    if is_intern_title(title):
        return Verdict(True, "internship wording in the title")
    yoe = years_required(text)
    if FULLTIME_RE.search(text) and yoe and yoe >= 1 and not SELF_RE.search(text):
        return Verdict(False, f"full-time role requiring {yoe}+ years of experience, no internship wording")
    if SELF_RE.search(text):
        return Verdict(True, "description describes the role itself as an internship/trainee position")
    if duration_months is not None and duration_months <= 12 and not (yoe and yoe >= 1):
        return Verdict(True, f"fixed duration of {duration_months:g} months")
    if MENTION_RE.search(text):
        return Verdict(False, "full-time role that only mentions interns")
    if re.search(rf"\b({INTERN_WORDS})s?\b", text, re.I):
        return Verdict(True, "internship wording in the description (ambiguous)", ambiguous=True)
    return Verdict(False, "no internship wording in title or description")


TIEBREAK_SYSTEM = (
    "Decide whether a job posting is itself an internship-type role (internship, trainee, apprenticeship, "
    "co-op, working student, summer analyst, graduate engineer trainee). A full-time role that only mentions "
    "interns is NOT. Respond with JSON {\"is_internship\": bool, \"reason\": one short sentence quoting the page}."
)


async def tiebreak(llm, title: str, description: str) -> Verdict | None:
    if llm is None or not llm.available:
        return None
    out = await llm.json(TIEBREAK_SYSTEM, f"TITLE: {title}\n\nTEXT:\n{(description or '')[:6000]}")
    if not isinstance(out, dict) or "is_internship" not in out:
        return None
    return Verdict(bool(out["is_internship"]), f"LLM: {str(out.get('reason', ''))[:200]}")
