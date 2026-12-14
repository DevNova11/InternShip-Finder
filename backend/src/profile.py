"""Stage 1: understand the student.

Inputs: explicit fields + optional free text + optional resume text.
Output: a structured profile (hard/soft skills, tools, domains, roles, degree, branch, grad year,
skill evidence levels) and 6-10 search queries.

Privacy: resume and free text are used only inside build_profile(). They are never cached,
logged, exported or returned; only job-relevant skills/levels survive. Project names are not kept.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Literal

from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from .skills import SOFT_SKILLS, canonical_skill, expand_roles, skill_levels, skills_in_text

MODES = {
    "broad": "Searches ATS boards, employer careers pages and job platforms for live internships matching "
             "your roles. Widest coverage and finds companies you didn't know; more noise and more pages to check.",
    "companies": "Goes straight to the careers page / ATS board of each company you list. Most authoritative and "
                 "cheapest per result, but only as good as your list.",
    "hybrid": "Both, merged and de-duplicated. Your companies get a +10 priority boost and their own section. "
              "Best coverage; slowest and uses the most TinyFish calls.",
}


def clean_list(values) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[,\n;]", values)
    seen, out = set(), []
    for v in values or []:
        v = " ".join(str(v).split())
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


class Preferences(BaseModel):
    """Optional. Preferences change scores only; they never remove a result."""
    locations: list[str] = Field(default_factory=list)
    work_mode: Literal["any", "remote", "hybrid", "onsite"] = "any"
    min_duration_months: float | None = Field(default=None, ge=0, le=24)
    stipend_min: int | None = Field(default=None, ge=0, description="INR per month")
    domains: list[str] = Field(default_factory=list, description="e.g. fintech, healthcare, robotics")

    @field_validator("locations", "domains", mode="before")
    @classmethod
    def _split(cls, v):
        return clean_list(v)


class StudentProfile(BaseModel):
    skills: list[str] = Field(default_factory=list, description="hard skills, tools, languages")
    soft_skills: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    roles: list[str] = Field(min_length=1)
    degree: str = ""
    branch: str = ""
    grad_year: int | None = Field(default=None, ge=2020, le=2035)
    skill_levels: dict[str, int] = Field(default_factory=dict, description="1 mentioned, 2 project, 3 work")
    role_family: list[str] = Field(default_factory=list)

    @field_validator("skills", "soft_skills", "domains", "roles", mode="before")
    @classmethod
    def _split(cls, v):
        return clean_list(v)

    def level(self, skill: str) -> int:
        return self.skill_levels.get(canonical_skill(skill), 1)


MODE_ALIASES = {"discover": "broad", "target-company": "companies", "target-companies": "companies"}
_URLISH = re.compile(r"^(https?://|www\.)|^[\w-]+(\.[\w-]+)+(/\S*)?$", re.I)


class SearchRequest(BaseModel):
    profile: StudentProfile
    prefs: Preferences = Field(default_factory=Preferences)
    mode: Literal["broad", "companies", "hybrid"] = "hybrid"
    companies: list[str] = Field(default_factory=list, description="company names or careers URLs")
    about_text: str | None = Field(default=None, exclude=True, repr=False)
    resume_text: str | None = Field(default=None, exclude=True, repr=False)
    country: str = Field(default="IN", pattern=r"^[A-Z]{2}$")
    allow_agent: bool = True
    max_agent_runs: int = Field(default=5, ge=0, le=5)
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @field_validator("mode", mode="before")
    @classmethod
    def _mode_alias(cls, v):
        """Accept the spec's names too: discover -> broad, target-company -> companies."""
        return MODE_ALIASES.get(str(v).strip().lower(), v) if isinstance(v, str) else v

    @field_validator("companies", mode="before")
    @classmethod
    def _split(cls, v):
        return clean_list(v)

    @field_validator("companies")
    @classmethod
    def _validate_companies(cls, v: list[str]) -> list[str]:
        """Each entry is a company name or a careers URL. URLs are normalised to https and must have a real host."""
        out, bad = [], []
        for entry in v:
            if _URLISH.match(entry):
                url = entry if re.match(r"^https?://", entry, re.I) else "https://" + entry
                u = urlparse(url)
                if u.scheme not in ("http", "https") or "." not in u.netloc or " " in url:
                    bad.append(entry)
                    continue
                out.append(url)
            elif re.search(r"[A-Za-z]", entry) and len(entry) <= 120:
                out.append(entry)
            else:
                bad.append(entry)
        if bad:
            raise ValueError(f"not a company name or careers URL: {', '.join(bad)}")
        return out

    @model_validator(mode="after")
    def _companies_required(self):
        if self.mode in ("companies", "hybrid") and not self.companies:
            raise ValueError("target companies are required for the 'target-company' and 'hybrid' modes: add at least "
                             "one company name or careers URL, or choose 'discover'")
        return self


PROFILE_SYSTEM = (
    "You read a student's free-text description and/or resume and extract ONLY job-relevant facts for an "
    "internship matcher. Return JSON: {\"hard_skills\": [], \"tools\": [], \"soft_skills\": [], \"domains\": [], "
    "\"roles\": [], \"degree\": str|null, \"branch\": str|null, \"grad_year\": int|null, "
    "\"skill_evidence\": {skill: \"mentioned\"|\"project\"|\"work\"}}. Only include items stated in the text. "
    "Never return names, contact details, addresses, dates of birth, grades, school names, employer names, "
    "or project titles."
)

_DEGREE_RE = re.compile(r"\b(b\.?\s?tech|b\.?e\.?|b\.?sc|bca|bba|b\.?com|m\.?\s?tech|m\.?e\.?|m\.?sc|mca|mba|m\.?s\.?|ph\.?d|"
                        r"bachelor'?s?|master'?s?|diploma)\b", re.I)
_BRANCH_RE = re.compile(r"\b(computer science|cse|information technology|electronics and communication|ece|eee|"
                        r"electrical|mechanical|civil|chemical|data science|artificial intelligence|biotech\w*)\b", re.I)
_YEAR_RE = re.compile(r"\b(?:class of|graduat\w*|batch|expected|passing out)\D{0,15}(20[2-3]\d)\b", re.I)


async def build_profile(req: SearchRequest, llm) -> tuple[StudentProfile, list[str]]:
    """Merge explicit fields with what the free text / resume shows. Returns (profile, notes)."""
    p = req.profile.model_copy(deep=True)
    text = "\n".join(t for t in (req.about_text, req.resume_text) if t)[:20000]
    notes: list[str] = []
    hard, soft, tools, domains, roles, evidence = [], [], [], [], [], {}
    degree = branch = None
    grad = None
    if text.strip():
        low = text.lower()
        if llm is not None and llm.available:
            try:
                out = await llm.json(PROFILE_SYSTEM, text, cache=False)  # never cached: contains personal text
                def grounded(xs):
                    return [x for x in xs or [] if isinstance(x, str) and x.lower() in low]
                hard, tools = grounded(out.get("hard_skills")), grounded(out.get("tools"))
                soft, domains, roles = grounded(out.get("soft_skills")), grounded(out.get("domains")), grounded(out.get("roles"))
                degree = out.get("degree") if isinstance(out.get("degree"), str) and out["degree"].lower() in low else None
                branch = out.get("branch") if isinstance(out.get("branch"), str) and out["branch"].lower() in low else None
                g = out.get("grad_year")
                grad = int(g) if str(g).isdigit() and str(g) in text else None
                lvl = {"mentioned": 1, "project": 2, "work": 3}
                evidence = {canonical_skill(k): lvl.get(v, 1) for k, v in (out.get("skill_evidence") or {}).items()
                            if isinstance(k, str) and k.lower() in low}
                notes.append("profile parsed with Gemini")
            except Exception as e:  # fall back to rules, never fail the search
                notes.append(f"LLM profile parse failed ({type(e).__name__}); used rules")
        if not (hard or tools):
            found = skills_in_text(text, include_soft=True)
            hard = sorted(found - SOFT_SKILLS)
            soft = soft or sorted(found & SOFT_SKILLS)
            m = _DEGREE_RE.search(text)
            degree = degree or (m.group(0) if m else None)
            m = _BRANCH_RE.search(text)
            branch = branch or (m.group(0) if m else None)
            m = _YEAR_RE.search(text)
            grad = grad or (int(m.group(1)) if m else None)
            notes.append("profile parsed with the skill alias map")
    all_hard = [canonical_skill(s) for s in p.skills + hard + tools]
    p.skills = clean_list(all_hard)
    p.soft_skills = clean_list([canonical_skill(s) for s in p.soft_skills + soft])
    p.domains = clean_list(p.domains + domains)
    p.roles = clean_list(p.roles + roles)
    p.degree = p.degree or (degree or "")
    p.branch = p.branch or (branch or "")
    p.grad_year = p.grad_year or grad
    levels = skill_levels(p.skills, text) if text else {}
    levels.update(evidence)
    p.skill_levels = {canonical_skill(s): levels.get(canonical_skill(s), 1) for s in p.skills}
    p.role_family = expand_roles(p.roles)
    return p, notes


def target_year(today: date | None = None) -> int:
    """Internship season being recruited for: next summer once the current one is over."""
    today = today or date.today()
    return today.year + 1 if today.month >= 7 else today.year


def generate_queries(p: StudentProfile, prefs: Preferences, country: str, today: date | None = None,
                     ats_domains: list[str] | None = None, platform_domains: list[str] | None = None) -> list[tuple[str, dict]]:
    """6-10 (query, params) pairs: role x skill x location x time across ATS, careers pages and platforms."""
    year = target_year(today)
    locs = [l for l in prefs.locations if l.lower() != "remote"] or (["India"] if country == "IN" else [""])
    fam = p.role_family or expand_roles(p.roles)
    primary, alt = p.roles[0], (fam[1] if len(fam) > 1 else p.roles[0])
    second_role = p.roles[1] if len(p.roles) > 1 else None
    top_skill = max(p.skills, key=lambda s: p.level(s), default=None) if p.skills else None
    web = {"location": country}
    ats = {"include_domains": ",".join(ats_domains or [])}
    plat = {"include_domains": ",".join(platform_domains or []), "location": country}
    q: list[tuple[str, dict]] = [
        (f"{primary} {year} {locs[0]}".strip(), ats),
        (f"{alt} {locs[0]}".strip(), ats),
        (f"{primary} {locs[0]} careers {year}".strip(), web),
        (f"{primary} {top_skill} {locs[0]}".strip() if top_skill else f"{alt} {year} {locs[0]}".strip(), web),
        (f"{primary} {locs[0]}".strip(), plat),
        (f"{alt} {year}".strip(), plat),
    ]
    if len(locs) > 1:
        q.append((f"{primary} {locs[1]}", web))
    if second_role:
        q.append((f"{second_role} {year} {locs[0]}".strip(), ats))
        q.append((f"{second_role} {locs[0]}".strip(), web))
    if prefs.work_mode in ("any", "remote"):
        q.append((f"remote {primary} {year}", web))
    seen, out = set(), []
    for text, params in q:
        text = " ".join(text.split())
        if not re.search(r"intern|trainee|apprentice|summer analyst|co-?op", text, re.I):
            text += " internship"
        if text.lower() not in seen:
            seen.add(text.lower())
            out.append((text, params))
    return out[:10]
