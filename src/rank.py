"""Stage 6 (scoring): 0-100 match score.

  skills        40  required skills count double vs nice-to-have (no skills stated: up to 20, scaled
                    by title fit); a posting skill is matched by alias,
                    by a related skill (PyTorch -> Deep Learning) or by Gemini embedding similarity;
                    credit scales with evidence level (mentioned 0.7, project 0.85, work 1.0)
  role fit      15  title family similarity (10) + domain match (5)
  eligibility   15  batch / degree: pass 15, unclear 7, fail 0 + red flag (never hidden)
  location/mode 10
  stipend/dur   10  5 + 5; "not stated" is neutral (2.5 each)
  freshness      5  posted < 7 days = 5, linear decay to 0 at 60 days, unknown = 2.5
  authority      5  official careers site 5, employer ATS 4, job platform 2

Preferences never filter; they only score and add "below your prefs" badges.
The one-line rationale is written by Gemini from these numbers only (template without a key).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date

from rapidfuzz import fuzz

from . import config
from .models import Posting
from .normalize import normalize_locations
from .profile import Preferences, StudentProfile
from .skills import RELATED, canonical_skill, skills_in_text  # noqa: F401  (skills_in_text re-exported)

MAX = {"skills": 40, "role": 15, "eligibility": 15, "location": 10, "stipend_duration": 10, "freshness": 5, "authority": 5}
LEVEL_CREDIT = {1: 0.7, 2: 0.85, 3: 1.0}
INDIRECT = 0.8  # related-skill / embedding match is worth 80% of a direct match
AUTHORITY_PTS = {"official career site": 5, "employer-linked ATS": 4, "job platform": 2}
_PG = re.compile(r"\b(m\.?\s?tech|m\.?sc|m\.?s\b|mca|mba|master'?s|postgraduate|ph\.?d)\b", re.I)
_UG = re.compile(r"\b(b\.?\s?tech|b\.?e\b|b\.?sc|bca|bachelor'?s|undergraduate)\b", re.I)


_ROLE_STOP = re.compile(r"\b(intern(ship)?s?|trainee|apprentice(ship)?|co-?op|summer|winter|spring|fall|20\d\d|"
                        r"remote|hybrid|onsite|on-site|india|graduate|student|program(me)?|hiring|the|and|of|for|in|"
                        r"\d+\s*months?)\b", re.I)
_ROLE_ABBR = {"sde": "software development engineer", "swe": "software engineer", "ml": "machine learning",
              "ai": "artificial intelligence", "bi": "business intelligence", "ui": "user interface",
              "ux": "user experience", "qa": "quality assurance", "apm": "associate product manager",
              "dev": "developer", "fe": "frontend", "be": "backend"}


def role_core(title: str) -> str:
    """Title without internship words, years, places or brackets; abbreviations expanded."""
    t = re.sub(r"\(.*?\)|\[.*?\]|\|.*$", " ", title.lower())
    t = re.sub(r"[^a-z0-9+# ]", " ", t)
    t = " ".join(_ROLE_ABBR.get(w, w) for w in t.split())
    return " ".join(_ROLE_STOP.sub(" ", t).split())


def label_for(score: int) -> str:
    return "Strong" if score >= 80 else "Good" if score >= 60 else "Stretch" if score >= 40 else "Low"


def _cos(a: list[float], b: list[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


class SkillMatcher:
    """Decides whether a profile has a posting skill: direct alias, related skill, or embedding."""

    def __init__(self, profile: StudentProfile, vectors: dict[str, list[float]] | None = None):
        self.profile = profile
        self.have = {canonical_skill(s): profile.level(s) for s in profile.skills}
        self.vectors = vectors or {}

    def match(self, skill: str) -> tuple[str | None, float]:
        """Return (profile skill that covers it, credit 0-1)."""
        s = canonical_skill(skill)
        if s in self.have:
            return s, LEVEL_CREDIT.get(self.have[s], 0.7)
        for h, lvl in self.have.items():
            if s in RELATED.get(h, set()):
                return h, LEVEL_CREDIT.get(lvl, 0.7) * INDIRECT
        if self.vectors and s.lower() in self.vectors:
            best, best_sim = None, 0.0
            for h in self.have:
                v = self.vectors.get(h.lower())
                if v:
                    sim = _cos(self.vectors[s.lower()], v)
                    if sim > best_sim:
                        best, best_sim = h, sim
            if best and best_sim >= config.EMBED_MATCH_THRESHOLD:
                return best, LEVEL_CREDIT.get(self.have[best], 0.7) * INDIRECT
        return None, 0.0


def _eligibility(p: Posting, prof: StudentProfile) -> tuple[float, str, list[str]]:
    flags, checks = [], []
    if p.batch_years:
        if prof.grad_year is None:
            checks.append("unclear")
        elif prof.grad_year in p.batch_years:
            checks.append("pass")
        else:
            checks.append("fail")
            flags.append(f"batch restricted to {', '.join(map(str, p.batch_years))}; you graduate {prof.grad_year}")
    elig = " ".join([p.eligibility or ""] + p.degrees)
    if elig.strip() and prof.degree:
        needs_pg = bool(_PG.search(elig)) and not _UG.search(elig)
        if needs_pg and not _PG.search(prof.degree):
            checks.append("fail")
            flags.append("requires a postgraduate degree")
        else:
            checks.append("pass")
    if "fail" in checks:
        return 0.0, "fail", flags
    if "pass" in checks and "unclear" not in checks:
        return 15.0, "pass", flags
    return 7.0, "unclear", flags


def score_posting(p: Posting, prof: StudentProfile, prefs: Preferences, today: date | None = None,
                  matcher: SkillMatcher | None = None) -> Posting:
    today = today or date.today()
    matcher = matcher or SkillMatcher(prof)
    comp, notes, below = {}, {}, []

    # role fit (15) = title family (10) + domain (5)
    title = role_core(p.role_title)
    cands = [role_core(r) for r in prof.roles + prof.role_family]
    sim = max((fuzz.token_set_ratio(title, c) for c in cands if c and title), default=0)
    title_pts = 10.0 if sim >= 85 else max(0.0, (sim - 40) / 45 * 10)
    doms = prof.domains + prefs.domains
    text = f"{p.company or ''} {p.role_title} {p.description or ''}".lower()
    if doms:
        dom_hit = any(d.lower() in text for d in doms)
        dom_pts = 5.0 if dom_hit else 0.0
        if not dom_hit and prefs.domains:
            below.append("domain")
    else:
        dom_pts = 5.0
    comp["role"] = title_pts + dom_pts
    notes["role"] = f"title similarity {sim:.0f}/100" + ("" if dom_pts or not doms else "; outside your domains")

    # skills (40)
    weighted = [(s, 2) for s in p.skills_required] + [(s, 1) for s in p.skills_nice if s not in p.skills_required]
    if not weighted:  # nothing extracted: fall back to skills named anywhere in the text
        weighted = [(s, 1) for s in sorted(skills_in_text(p.description or ""))]
    matched, missing = [], []
    if weighted:
        got = 0.0
        for s, w in weighted:
            by, credit = matcher.match(s)
            if by:
                got += credit * w
                matched.append(by if by == canonical_skill(s) else f"{by} (~{canonical_skill(s)})")
            else:
                missing.append(canonical_skill(s))
        comp["skills"] = 40 * got / sum(w for _, w in weighted)
        notes["skills"] = f"{len(matched)}/{len(weighted)} posting skills covered"
    else:  # no skills stated: estimate from title fit (max half of 40) instead of a flat neutral
        comp["skills"] = 20.0 * sim / 100
        notes["skills"] = "posting states no skills; estimated from title fit"

    # eligibility (15)
    comp["eligibility"], verdict, flags = _eligibility(p, prof)
    notes["eligibility"] = verdict

    # location / mode (10)
    want = {l.lower() for loc in prefs.locations for l in normalize_locations(loc)}
    locs = {l.lower() for l in p.locations}
    remote_ok = prefs.work_mode in ("any", "remote") or "remote" in want
    if not want and prefs.work_mode == "any":
        loc_pts = 10.0
    elif "remote" in locs or p.work_mode == "remote":
        loc_pts = 10.0 if remote_ok else 3.0
    elif not locs:
        loc_pts = 5.0
    elif not want or locs & want:
        loc_pts = 10.0
    else:
        loc_pts = 0.0
    if prefs.work_mode != "any" and p.work_mode and p.work_mode != prefs.work_mode:
        loc_pts = max(0.0, loc_pts - 5)
        below.append("work mode")
    if loc_pts < 5:
        below.append("location")
    comp["location"] = loc_pts
    notes["location"] = ", ".join(p.locations) or "location not stated"

    # stipend (5) + duration (5)
    if p.stipend_unpaid:
        st = 0.0 if prefs.stipend_min else 2.5
        if prefs.stipend_min:
            below.append("stipend")
    elif p.stipend_inr_month is None:
        st = 2.5
    elif not prefs.stipend_min or p.stipend_inr_month >= prefs.stipend_min:
        st = 5.0
    else:
        st = 5.0 * p.stipend_inr_month / prefs.stipend_min
        below.append("stipend")
    if p.duration_months is None:
        du = 2.5
    elif not prefs.min_duration_months or p.duration_months >= prefs.min_duration_months:
        du = 5.0
    else:
        du = 5.0 * p.duration_months / prefs.min_duration_months
        below.append("duration")
    comp["stipend_duration"] = st + du
    notes["stipend_duration"] = (f"stipend ₹{p.stipend_inr_month:,}/mo" if p.stipend_inr_month else "stipend not stated") + \
        (f", {p.duration_months:g} months" if p.duration_months else ", duration not stated")

    # freshness (5)
    if p.posted_iso:
        age = (today - date.fromisoformat(p.posted_iso)).days
        comp["freshness"] = 5.0 if age < 7 else max(0.0, 5.0 * (60 - age) / 53)
        notes["freshness"] = f"posted {age} days ago"
    else:
        comp["freshness"] = 2.5
        notes["freshness"] = "posted date not stated"

    # authority (5)
    comp["authority"] = float(AUTHORITY_PTS[p.source_type])
    notes["authority"] = p.source_type

    if p.deadline and p.deadline not in ("rolling",) and p.deadline < today.isoformat():
        flags.append("deadline has passed")
    score = int(round(sum(comp.values())))
    q = p.model_copy(update={
        "match_score": score, "components": {k: round(v, 1) for k, v in comp.items()}, "max_components": dict(MAX),
        "matched_skills": list(dict.fromkeys(matched)), "missing_skills": list(dict.fromkeys(missing)),
        "red_flags": flags, "below_prefs": list(dict.fromkeys(below)), "label": label_for(score),
        "priority": score + (10 if p.from_target else 0),
    })
    q._notes = notes
    q.why_not_higher = why_not_higher(q)
    return q


def why_not_higher(p: Posting) -> list[str]:
    """Missing points per component, largest first."""
    notes = p._notes or {}
    out = []
    for k, mx in sorted(MAX.items(), key=lambda kv: -(kv[1] - p.components.get(kv[0], 0))):
        lost = mx - p.components.get(k, 0)
        if lost >= 0.5:
            out.append(f"-{lost:.0f} {k.replace('_', '/')}: {notes.get(k, '')}".rstrip(": "))
    return out


def order_missing_by_frequency(postings: list[Posting], top_n: int = 10) -> Counter:
    """Rank each posting's missing skills by how often they are missing across the top results."""
    freq = Counter(s for p in postings[:top_n] for s in p.missing_skills)
    for p in postings:
        p.missing_skills = sorted(p.missing_skills, key=lambda s: (-freq.get(s, 0), s))
    return freq


def template_rationale(p: Posting) -> str:
    parts = [f"{p.label} match ({p.match_score}/100)"]
    if p.matched_skills:
        parts.append(f"covers {', '.join(p.matched_skills[:3])}")
    if p.missing_skills:
        parts.append(f"missing {', '.join(p.missing_skills[:2])}")
    if p.red_flags:
        parts.append(p.red_flags[0])
    elif p.below_prefs:
        parts.append(f"below your prefs on {', '.join(p.below_prefs)}")
    return "; ".join(parts) + "."


RATIONALE_SYSTEM = (
    "Write a one-line (max 25 words) rationale for each internship match, using ONLY the numbers and lists "
    "given. Do not add facts. Respond with JSON {\"lines\": {id: line}}."
)


async def rank(postings: list[Posting], prof: StudentProfile, prefs: Preferences, llm=None,
               today: date | None = None) -> tuple[list[Posting], dict]:
    vectors = None
    if llm is not None and llm.available:
        names = sorted({canonical_skill(s) for p in postings for s in p.skills_required + p.skills_nice}
                       | {canonical_skill(s) for s in prof.skills})
        vecs = await llm.embed(names) if names else None
        if vecs:
            vectors = {n.lower(): v for n, v in zip(names, vecs)}
    matcher = SkillMatcher(prof, vectors)
    scored = [score_posting(p, prof, prefs, today, matcher) for p in postings]
    scored.sort(key=lambda p: (-(p.priority or 0), -(p.match_score or 0), p.company or "", p.role_title))
    freq = order_missing_by_frequency(scored)
    for p in scored:
        p.explanation = template_rationale(p)
    method = "formula + alias/related skills"
    if vectors:
        method = "formula + Gemini embeddings"
    if llm is not None and llm.available and scored:
        for i in range(0, min(len(scored), 60), 15):
            chunk = scored[i:i + 15]
            facts = {str(j): {"score": p.match_score, "label": p.label, "components": p.components,
                              "max": MAX, "matched": p.matched_skills[:6], "missing": p.missing_skills[:6],
                              "red_flags": p.red_flags, "below_prefs": p.below_prefs}
                     for j, p in enumerate(chunk)}
            try:
                out = await llm.json(RATIONALE_SYSTEM, str(facts))
                lines = (out or {}).get("lines", {}) if isinstance(out, dict) else {}
                for j, p in enumerate(chunk):
                    if isinstance(lines.get(str(j)), str) and lines[str(j)].strip():
                        p.explanation = lines[str(j)].strip()[:240]
            except Exception:
                break  # template rationales stay
        method += " + Gemini rationale"
    for p in scored:
        p.match_method = method
    return scored, {"missing_skill_frequency": freq.most_common(10), "method": method}
