"""Run the pipeline from the terminal (same pipeline the UI uses).

python -m src.cli --roles "SDE intern" --skills "python,react,sql" --grad-year 2027 --locations Bengaluru
python -m src.cli --mode companies --companies "Acme, https://careers.example.com" --roles "data analyst intern"
"""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from pydantic import ValidationError

from .pipeline import run_search
from .profile import Preferences, SearchRequest, StudentProfile


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--roles", required=True)
    ap.add_argument("--skills", default="")
    ap.add_argument("--degree", default="")
    ap.add_argument("--grad-year", type=int)
    ap.add_argument("--resume", help="path to a plain-text resume (read once, never stored)")
    ap.add_argument("--locations", default="")
    ap.add_argument("--work-mode", default="any", choices=["any", "remote", "hybrid", "onsite"])
    ap.add_argument("--stipend-min", type=int)
    ap.add_argument("--min-duration", type=float)
    ap.add_argument("--domains", default="")
    ap.add_argument("--mode", choices=["broad", "discover", "companies", "target-company", "hybrid"], default="hybrid")
    ap.add_argument("--companies", default="")
    ap.add_argument("--no-agent", action="store_true")
    ap.add_argument("--max-agent-runs", type=int, default=5)
    ap.add_argument("--session")
    a = ap.parse_args()
    try:
        req = _request(a)
    except ValidationError as e:
        ap.error("; ".join(err["msg"] for err in e.errors()))
    await _stream(req)


def _request(a) -> SearchRequest:
    return SearchRequest(
        profile=StudentProfile(skills=a.skills, roles=a.roles, degree=a.degree, grad_year=a.grad_year),
        prefs=Preferences(locations=a.locations, work_mode=a.work_mode, stipend_min=a.stipend_min,
                          min_duration_months=a.min_duration, domains=a.domains),
        mode=a.mode, companies=a.companies, allow_agent=not a.no_agent, max_agent_runs=a.max_agent_runs,
        session_id=a.session,
        resume_text=Path(a.resume).read_text(encoding="utf-8", errors="ignore") if a.resume else None)


async def _stream(req: SearchRequest):
    async for ev in run_search(req):
        t = ev["type"]
        if t == "progress":
            print(f"[{ev.get('stage')}] {ev.get('message')}")
        elif t == "source_error":
            print(f"  ! [{ev.get('category')}] {ev.get('source')}: {ev.get('reason')}")
        elif t == "budget":
            print(f"  $ search {ev['search']} | fetch {ev['fetch_urls']} urls | agent {ev['agent_runs']}/{ev['agent_cap']} "
                  f"| ats {ev['ats_json']} | llm {ev['llm_calls']} | cache hits {ev['cache_hits']}")
        elif t == "fatal":
            print(f"FATAL: {ev['message']}")
        elif t == "result":
            rows = ev["rows"]
            print(f"\n{len(rows)} results  |  coverage {ev['meta']['coverage']}")
            for r in rows[:30]:
                x, e = r["result"], r["extra"]
                print(f"{x['match_score']:>3} {e['label'] or '':<7} {x['status']:<10} {x['confidence']:.2f} "
                      f"{x['source_type'][:9]:<9} {x['company'][:20]:<20} {x['role_title'][:42]:<42} "
                      f"{x['deadline'][:10]:<10} {x['stipend'][:22]}")
            print("\nskill gap:", [(g['skill'], g['missing_in']) for g in ev["meta"]["skill_gap"]])
            print("dropped:", len(ev["meta"]["dropped"]), "| exports:", ev["exports"]["csv"])


if __name__ == "__main__":
    asyncio.run(main())
