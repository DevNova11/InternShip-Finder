"""Stage 8: the exact output schema, CSV / JSON / .ics files.

Missing values are written as "not stated"; nothing is filled in.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config
from .models import MODE_OUT, NOT_STATED, WORK_MODE_OUT, MatchRationale, Posting, Result

RESULT_FIELDS = list(Result.model_fields)


def _ns(v) -> str:
    return v if isinstance(v, str) and v.strip() else NOT_STATED


def _http(u: str | None) -> bool:
    return isinstance(u, str) and u.startswith(("http://", "https://"))


def to_result(p: Posting, search_mode: str) -> Result:
    urls = [u for u in dict.fromkeys([p.source_url] + p.all_source_urls) if _http(u)]
    return Result(
        search_mode=MODE_OUT.get(search_mode, search_mode),
        company=_ns(p.company),
        role_title=p.role_title,
        source_type=p.source_type,
        source_url=p.source_url,
        location=_ns(p.location),
        work_mode=WORK_MODE_OUT.get((p.work_mode or "").lower(), NOT_STATED),
        duration=_ns(p.duration),
        stipend=_ns(p.stipend),
        eligibility=_ns(p.eligibility),
        skills_required=p.skills_required,
        deadline=p.deadline if p.deadline else NOT_STATED,
        apply_url=p.apply_url if _http(p.apply_url) else p.source_url,
        preferred_source=p.source_url,  # merge() keeps the most authoritative source as the base record
        all_source_urls=urls,
        retrieved_at=p.retrieved_at,
        match_score=max(0, min(100, int(p.match_score or 0))),
        match_rationale=MatchRationale(matched_skills=p.matched_skills, missing_skills=p.missing_skills,
                                       explanation=p.explanation or ""),
        status=p.status if p.status in ("open", "closed", "unverified") else "unverified",
        confidence=max(0.0, min(1.0, p.confidence if p.confidence is not None else 0.0)),
    )


def to_ics(postings: list[Posting]) -> str:
    """One all-day event per ISO deadline."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//internship-finder//EN", "CALSCALE:GREGORIAN"]
    for i, p in enumerate(postings):
        if not p.deadline or p.deadline == "rolling":
            continue
        d = p.deadline.replace("-", "")
        summary = f"Deadline: {p.role_title} - {p.company or 'company not stated'}".replace(",", "\\,").replace(";", "\\;")
        lines += ["BEGIN:VEVENT", f"UID:{d}-{i}-{abs(hash(p.apply_url))}@internship-finder", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{d}", f"SUMMARY:{summary}", f"URL:{p.apply_url}",
                  f"DESCRIPTION:Apply: {p.apply_url} (deadline as stated on {p.source_url})", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def export(postings: list[Posting], search_mode: str, session_id: str, meta: dict) -> dict[str, str]:
    out_dir: Path = config.EXPORT_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    results = [to_result(p, search_mode).model_dump() for p in postings]
    paths = {"json": out_dir / "internships.json", "csv": out_dir / "internships.csv",
             "ics": out_dir / "deadlines.ics", "postings": out_dir / "postings.json"}
    paths["json"].write_text(json.dumps({"meta": meta, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    with paths["csv"].open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=RESULT_FIELDS)
        w.writeheader()
        for r in results:
            row = dict(r)
            mr = row.pop("match_rationale")
            row["match_rationale"] = (f"matched: {', '.join(mr['matched_skills']) or 'none'} | missing: "
                                      f"{', '.join(mr['missing_skills']) or 'none'} | {mr['explanation']}")
            row["skills_required"] = "; ".join(row["skills_required"]) or NOT_STATED
            row["all_source_urls"] = " ".join(row["all_source_urls"])
            w.writerow(row)
    paths["ics"].write_text(to_ics(postings), encoding="utf-8")
    # internal: full working records, so preferences / a second profile can be re-scored without refetching
    paths["postings"].write_text(json.dumps([p.model_dump() for p in postings], ensure_ascii=False), encoding="utf-8")
    return {k: str(v) for k, v in paths.items()}


def validate_export(out_dir: Path) -> list[str]:
    """Check an export folder against the output schema. Returns a list of problems (empty = valid).
    JSON rows are validated with the Result model; the CSV must have exactly RESULT_FIELDS as its header."""
    problems: list[str] = []
    data = json.loads((out_dir / "internships.json").read_text(encoding="utf-8"))
    for i, row in enumerate(data.get("results", [])):
        if list(row) != RESULT_FIELDS:
            problems.append(f"json row {i}: fields {list(row)} != schema")
        try:
            Result.model_validate(row)
        except Exception as e:  # pydantic.ValidationError
            problems.append(f"json row {i}: {e}")
    with (out_dir / "internships.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != RESULT_FIELDS:
            problems.append(f"csv header {reader.fieldnames} != schema")
        n = 0
        for n, row in enumerate(reader, 1):
            empty = [k for k in RESULT_FIELDS if not (row.get(k) or "").strip()]
            if empty:
                problems.append(f"csv row {n}: empty {empty}")
    if n != len(data.get("results", [])):
        problems.append(f"csv has {n} rows, json has {len(data.get('results', []))}")
    return problems
