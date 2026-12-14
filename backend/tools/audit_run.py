"""Audit one finished run (acceptance criterion H4 + output schema E).

  python tools/audit_run.py <job_id> [--sample 10] [--seed 1]

1. Validates exports/<job_id>/internships.{json,csv} against the output schema.
2. Picks up to N random results, re-opens each source_url with TinyFetch (a fresh fetch, not the run's cache) and
   checks that every stated field can be found on the page: role_title, company, location, duration, stipend,
   eligibility (exact wording), and the deadline's source snippet. "not stated" fields are skipped.
Writes exports/<job_id>/audit.json and prints a summary. Uses the TinyFish key from .env.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config  # noqa: E402
from src.client import SourceError, TinyFishClient  # noqa: E402
from src.export import validate_export  # noqa: E402
from src.models import NOT_STATED  # noqa: E402

CHECK_FIELDS = ("role_title", "company", "location", "duration", "stipend", "eligibility")


def norm(s: str) -> str:
    s = re.sub(r"[*_`#>|\\]", " ", s or "").lower()
    s = s.replace("’", "'").replace("–", "-").replace("—", "-").replace("₹", "inr ")
    return " ".join(s.split())


def found(value: str, page: str) -> bool:
    v = norm(value)
    if not v:
        return False
    if v in page:
        return True
    # multi-location / merged values ("Bengaluru; Pune") pass if every part is on the page
    parts = [norm(p) for p in re.split(r"[;|]", value) if norm(p)]
    return len(parts) > 1 and all(p in page for p in parts)


async def audit(job_id: str, sample: int, seed: int) -> dict:
    out_dir = config.EXPORT_DIR / job_id
    schema_problems = validate_export(out_dir)
    results = json.loads((out_dir / "internships.json").read_text(encoding="utf-8"))["results"]
    postings = {p["source_url"]: p for p in json.loads((out_dir / "postings.json").read_text(encoding="utf-8"))}
    picked = random.Random(seed).sample(results, min(sample, len(results)))

    client = TinyFishClient(job_id)
    checks = []
    try:
        data = await client.fetch([r["source_url"] for r in picked][:10], page_metadata=True, cache_tag="audit")
    except SourceError as e:
        await client.aclose()
        return {"job_id": job_id, "schema_problems": schema_problems, "error": f"fetch failed: {e}"}
    pages = {}
    for res in data.get("results", []):
        og = ((res.get("page_metadata") or {}).get("og") or {}).get("title") or ""
        hay = norm(f"{res.get('title') or ''}\n{og}\n{res.get('text') or ''}")  # title + og:title are part of the page
        pages[res.get("url")] = pages[res.get("final_url") or res.get("url")] = hay
    errors = {e.get("url"): e.get("error") for e in data.get("errors", [])}
    await client.aclose()

    for r in picked:
        url = r["source_url"]
        page = pages.get(url)
        row = {"role_title": r["role_title"], "company": r["company"], "source_url": url, "status": r["status"], "fields": {}}
        if page is None:
            row["page"] = f"could not re-open ({errors.get(url, 'no result')})"
            checks.append(row)
            continue
        row["page"] = "re-opened"
        feed = str(postings.get(url, {}).get("extraction_method", "")).startswith("ats_feed")
        row["extraction"] = postings.get(url, {}).get("extraction_method")
        for k in CHECK_FIELDS:
            v = r[k]
            if v and v != NOT_STATED:
                # ATS-feed values come from the employer's structured JSON feed, which can word them differently
                row["fields"][k] = "match" if found(v, page) else ("feed value, not in page text" if feed else "NOT FOUND")
        snip = (postings.get(url, {}).get("snippets") or {}).get("deadline")
        if r["deadline"] not in (NOT_STATED,) and snip:
            row["fields"]["deadline"] = "match" if found(snip, page) else "NOT FOUND"
        elif r["deadline"] not in (NOT_STATED, "rolling"):
            row["fields"]["deadline"] = "no snippet recorded"
        checks.append(row)

    reopened = [c for c in checks if c["page"] == "re-opened"]
    field_total = sum(len(c["fields"]) for c in reopened)
    field_ok = sum(v == "match" for c in reopened for v in c["fields"].values())
    summary = {
        "job_id": job_id, "schema_problems": schema_problems, "rows": len(results), "sampled": len(picked),
        "reopened": len(reopened), "fields_checked": field_total, "fields_matched": field_ok,
        "rows_fully_matching": sum(all(v == "match" for v in c["fields"].values()) for c in reopened),
        "not_found_on_page": sum(v == "NOT FOUND" for c in reopened for v in c["fields"].values()),
        "feed_values_not_in_page_text": sum(v.startswith("feed value") for c in reopened for v in c["fields"].values()),
        "checks": checks,
    }
    (out_dir / "audit.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("job_id")
    ap.add_argument("--sample", type=int, default=10)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    s = asyncio.run(audit(a.job_id, a.sample, a.seed))
    print(json.dumps({k: v for k, v in s.items() if k != "checks"}, indent=2))
    for c in s.get("checks", []):
        bad = {k: v for k, v in c["fields"].items() if v != "match"}
        print(f"- {c['role_title'][:50]} | {c['company'][:25]} | {c['page']} | "
              + (f"mismatch: {bad}" if bad else f"{len(c['fields'])} fields match"))


if __name__ == "__main__":
    main()
