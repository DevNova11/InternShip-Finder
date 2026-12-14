"""Streamlit UI for Internship Finder. Talks to the FastAPI backend (src/api.py).

Run:  uvicorn src.api:app --port 8000      then      streamlit run app.py
"""
from __future__ import annotations

import json
import os

import httpx
import pandas as pd
import streamlit as st

API = os.getenv("API_URL", "http://127.0.0.1:8000")
st.set_page_config(page_title="Internship Finder", layout="wide")

MODES = {
    "hybrid": "Hybrid (recommended)", "broad": "Broad web search", "companies": "My target companies only"}
FALLBACK_MODE_HELP = {
    "broad": "Widest coverage, finds companies you didn't know; more noise and more pages to check.",
    "companies": "Most authoritative and cheapest per result; only as good as your list.",
    "hybrid": "Both, merged; your companies get a +10 priority boost and their own section. Slowest.",
}


@st.cache_data(ttl=3600)
def mode_help() -> dict:
    try:
        return httpx.get(f"{API}/modes", timeout=5).json()
    except Exception:
        return FALLBACK_MODE_HELP


ss = st.session_state
ss.setdefault("rows", [])
ss.setdefault("meta", None)
ss.setdefault("errors", [])
ss.setdefault("log", [])
ss.setdefault("budget", {})
ss.setdefault("session_id", None)
ss.setdefault("exports", {})

# ------------------------------------------------------------------ inputs (sidebar)
with st.sidebar:
    st.header("Your profile")
    mode = st.radio("Search mode", list(MODES), format_func=MODES.get, index=0)
    st.caption(mode_help().get(mode, ""))
    with st.expander("How the modes differ"):
        for k, v in mode_help().items():
            st.markdown(f"**{MODES[k]}**: {v}")
    roles = st.text_input("Preferred roles (comma separated)", "SDE intern, data analyst intern")
    skills = st.text_area("Skills", "Python, SQL, React, JavaScript, Git", height=70)
    c1, c2 = st.columns(2)
    degree = c1.text_input("Degree", "B.Tech")
    grad_year = c2.number_input("Grad year", 2020, 2035, 2027)
    about = st.text_area("About you (optional free text)", "", height=70,
                         help="Used once to pick out job-relevant skills; never stored.")
    resume = st.text_area("Resume text (optional)", "", height=100,
                          help="Only job-relevant skills are extracted. The text itself is never stored, cached or exported.")
    up = st.file_uploader("...or upload resume (.txt)", type=["txt"])
    if up is not None:
        resume = up.read().decode("utf-8", errors="ignore")
    companies = st.text_area("Target companies: names or careers URLs, one per line", "", height=80,
                             disabled=(mode == "broad"))
    with st.expander("Optional preferences (affect ranking only, never filter)"):
        locations = st.text_input("Locations", "Bengaluru")
        work_mode = st.selectbox("Work mode", ["any", "remote", "hybrid", "onsite"])
        min_dur = st.number_input("Min duration (months, 0 = any)", 0.0, 24.0, 0.0, 1.0)
        stipend_min = st.number_input("Min stipend (INR / month, 0 = any)", 0, 500000, 0, 1000)
        domains = st.text_input("Domains (e.g. fintech, healthcare)", "")
    with st.expander("Budget"):
        allow_agent = st.checkbox("Allow TinyAgent (billed) for pages that need clicks", True)
        max_agent = st.slider("Max TinyAgent runs per search", 0, 5, 3)


def profile_payload(roles_, skills_, degree_, grad_):
    return {"roles": roles_, "skills": skills_, "degree": degree_, "grad_year": int(grad_) if grad_ else None}


def prefs_payload():
    return {"locations": locations, "work_mode": work_mode, "min_duration_months": min_dur or None,
            "stipend_min": stipend_min or None, "domains": domains}


def run(reuse_session: bool):
    body = {"profile": profile_payload(roles, skills, degree, grad_year), "prefs": prefs_payload(), "mode": mode,
            "companies": companies if mode != "broad" else "", "about_text": about or None,
            "resume_text": resume or None, "allow_agent": allow_agent, "max_agent_runs": max_agent}
    if reuse_session and ss.session_id:
        body["session_id"] = ss.session_id
    ss.rows, ss.errors, ss.log, ss.meta, ss.budget = [], [], [], None, {}
    live_table = st.empty()
    with st.status("Searching…", expanded=True) as status:
        budget_box = st.empty()
        try:
            with httpx.stream("POST", f"{API}/search", json=body, timeout=None) as r:
                if r.status_code != 200:
                    st.error(f"Backend error {r.status_code}: {r.read().decode()[:500]}")
                    return
                for line in r.iter_lines():
                    if not line:
                        continue
                    ev = json.loads(line)
                    t = ev["type"]
                    if t == "progress":
                        ss.log.append(f"[{ev.get('stage')}] {ev.get('message')}")
                        st.write(f"**{ev.get('stage')}**: {ev.get('message')}")
                        if ev.get("session_id"):
                            ss.session_id = ev["session_id"]
                    elif t == "source_error":
                        ss.errors.append(ev)
                        st.write(f":orange[{ev.get('category')}] {ev.get('source')}: {ev.get('reason')}")
                    elif t == "budget":
                        budget_box.info(f"Budget: {ev['search']} searches · {ev['fetch_urls']} fetched URLs · "
                                        f"{ev['agent_runs']}/{ev['agent_cap']} agent runs · {ev['ats_json']} ATS feed calls · "
                                        f"{ev['llm_calls']} LLM calls · {ev['cache_hits']} cache hits")
                        ss.budget = ev
                    elif t == "partial":
                        live_table.dataframe(pd.DataFrame([
                            {"score": r_["result"]["match_score"], "company": r_["result"]["company"],
                             "role": r_["result"]["role_title"], "status": r_["result"]["status"]}
                            for r_ in ev["rows"]]), use_container_width=True, height=240)
                        st.write(f"partial results after {ev['stage']}: {len(ev['rows'])}")
                    elif t == "result":
                        ss.rows, ss.meta, ss.exports = ev["rows"], ev["meta"], ev["exports"]
                        ss.session_id = ev["session_id"]
                    elif t == "fatal":
                        st.error(ev["message"])
            status.update(label=f"Done: {len(ss.rows)} internships", state="complete", expanded=False)
        except httpx.HTTPError as e:
            status.update(label="Backend not reachable", state="error")
            st.error(f"Could not reach the backend at {API} ({type(e).__name__}). Start it with "
                     "`uvicorn src.api:app --port 8000`.")
    live_table.empty()


def rescore(profile: dict, prefs: dict) -> list[dict]:
    r = httpx.post(f"{API}/rescore", json={"session_id": ss.session_id, "profile": profile, "prefs": prefs,
                                           "mode": mode}, timeout=120)
    r.raise_for_status()
    return r.json()["rows"]


# ------------------------------------------------------------------ header + actions
st.title("Internship Finder")
st.caption("TinyFish Search / Fetch / Agent · public ATS feeds · Gemini extraction and rationale")
b1, b2, b3 = st.columns([1, 1, 2])
if b1.button("Search", type="primary", use_container_width=True):
    run(reuse_session=False)
if b2.button("Change prefs & re-run", use_container_width=True, disabled=not ss.session_id,
             help="Re-runs with your edited inputs; today's fetches come from the disk cache."):
    run(reuse_session=True)
if b3.button("Re-score only (instant, no new fetches)", use_container_width=True, disabled=not ss.rows):
    ss.rows = rescore(profile_payload(roles, skills, degree, grad_year), prefs_payload())

if not ss.rows and not ss.meta:
    st.info("Fill in your profile on the left and press **Search**.")
    st.stop()

meta = ss.meta or {}
st.warning("Results are time-stamped (see *retrieved* on each row) and can change at any time. "
           "Always confirm details on the official page before applying.")

tab_results, tab_cov, tab_fail, tab_gap, tab_cmp, tab_track = st.tabs(
    ["Results", "Coverage", "Failed / blocked sources", "Skill gap", "Compare profiles", "Tracker"])

# ------------------------------------------------------------------ results
BADGE = {"Strong": "🟢 Strong", "Good": "🔵 Good", "Stretch": "🟠 Stretch", "Low": "⚪ Low"}


def tracker() -> dict:
    try:
        return httpx.get(f"{API}/tracker", timeout=5).json()
    except Exception:
        return {}


def render_row(r: dict, track: dict, key: str):
    x, e = r["result"], r["extra"]
    badges = [BADGE.get(e.get("label"), "")]
    if e.get("from_target"):
        badges.append("⭐ your company")
    badges += [f"⬇ below your prefs: {', '.join(e['below_prefs'])}"] if e.get("below_prefs") else []
    badges += [f"🚩 {f}" for f in e.get("red_flags", [])]
    head = f"**{x['match_score']}** · {x['role_title']} · {x['company']} · {x['status']} · confidence {x['confidence']:.2f}"
    with st.expander(head):
        st.markdown(" · ".join(b for b in badges if b))
        c1, c2, c3 = st.columns(3)
        c1.markdown(f"**Location** {x['location']}  \n**Work mode** {x['work_mode']}  \n**Duration** {x['duration']}")
        c2.markdown(f"**Stipend** {x['stipend']}  \n**Deadline** {x['deadline']}  \n**Status** {x['status']} "
                    f"({e.get('status_detail') or ''})")
        c3.markdown(f"**Source** {x['source_type']}  \n**Retrieved** {x['retrieved_at']}  \n"
                    f"[Apply]({x['apply_url']}) · [Source]({x['preferred_source']})")
        st.markdown(f"**Eligibility (as posted):** {x['eligibility']}")
        mr = x["match_rationale"]
        st.markdown(f"**Why it matches:** {mr['explanation']}  \n"
                    f"**Matched:** {', '.join(mr['matched_skills']) or 'none'}  \n"
                    f"**Missing:** {', '.join(mr['missing_skills']) or 'none'}")
        st.markdown("**Why this appears:** found via " + "; ".join(e.get("discovered_via") or ["?"])
                    + f". Classifier: {e.get('classifier_reason') or 'n/a'}. Extracted by {e.get('extraction_method')}.")
        with st.popover("Why not higher?"):
            comps, mx = e.get("components", {}), e.get("max_components", {})
            st.dataframe(pd.DataFrame([{"component": k, "points": comps.get(k, 0), "max": mx.get(k)} for k in mx]),
                         hide_index=True)
            for line in e.get("why_not_higher", []):
                st.write(line)
        if len(x["all_source_urls"]) > 1:
            st.markdown("**All sources:** " + " · ".join(f"[{i + 1}]({u})" for i, u in enumerate(x["all_source_urls"])))
        cur = (track.get(x["apply_url"]) or {}).get("status", "")
        opts = ["", "saved", "applied", "interview", "offer", "rejected"]
        new = st.selectbox("Track", opts, index=opts.index(cur) if cur in opts else 0, key=f"trk-{key}")
        if new != cur:
            httpx.post(f"{API}/tracker", json={"apply_url": x["apply_url"], "company": x["company"],
                                               "role_title": x["role_title"], "status": new or "removed"}, timeout=5)


with tab_results:
    rows = ss.rows
    f1, f2, f3, f4, f5 = st.columns(5)
    st_f = f1.multiselect("Status", ["open", "unverified", "closed"], ["open", "unverified"])
    src_f = f2.multiselect("Source type", ["official career site", "employer-linked ATS", "job platform"],
                           ["official career site", "employer-linked ATS", "job platform"])
    wm_f = f3.multiselect("Work mode", ["remote", "hybrid", "onsite", "not stated"], [])
    min_score = f4.slider("Min score", 0, 100, 40)
    q = f5.text_input("Search text")
    show_more = st.toggle("Show more (scores below 40)", value=False)

    def keep(r):
        x = r["result"]
        if x["status"] not in st_f or x["source_type"] not in src_f:
            return False
        if wm_f and x["work_mode"] not in wm_f:
            return False
        if x["match_score"] < (min_score if show_more else max(min_score, 40)):
            return False
        return not q or q.lower() in json.dumps(x).lower()
    shown = [r for r in rows if keep(r)]
    hidden_low = sum(1 for r in rows if r["result"]["match_score"] < 40)
    st.caption(f"{len(shown)} shown of {len(rows)} · {hidden_low} below 40 behind 'Show more' · "
               f"ranking: {meta.get('ranking', '')} · LLM: {meta.get('llm', '')}")
    track = tracker()
    target = [r for r in shown if r["extra"].get("from_target")]
    if target:
        st.subheader("Your companies")
        for i, r in enumerate(target):
            render_row(r, track, f"t{i}")
        st.subheader("Everything else")
    for i, r in enumerate([r for r in shown if not r["extra"].get("from_target")]):
        render_row(r, track, f"r{i}")

    st.divider()
    sid = ss.session_id
    d1, d2, d3 = st.columns(3)
    for col, kind, mime in ((d1, "csv", "text/csv"), (d2, "json", "application/json"), (d3, "ics", "text/calendar")):
        try:
            data = httpx.get(f"{API}/exports/{sid}/{kind}", timeout=10).content
            col.download_button(f"Download {kind.upper()}", data, file_name=f"internships-{sid}.{kind}", mime=mime,
                                use_container_width=True)
        except Exception:
            col.caption(f"{kind} export unavailable")

# ------------------------------------------------------------------ coverage
with tab_cov:
    cov = meta.get("coverage", {})
    st.subheader("Results by source category")
    st.dataframe(pd.DataFrame([{"source category": k, "results": v} for k, v in cov.get("by_source_type", {}).items()]),
                 hide_index=True)
    st.subheader("Results by status")
    st.dataframe(pd.DataFrame([{"status": k, "results": v} for k, v in cov.get("by_status", {}).items()]), hide_index=True)
    st.subheader("TinyFish budget used")
    st.json(meta.get("budget", ss.budget))
    st.subheader("Dropped as not internships (with reasons)")
    st.dataframe(pd.DataFrame(meta.get("dropped", [])), hide_index=True, use_container_width=True)

# ------------------------------------------------------------------ failures
with tab_fail:
    errs = meta.get("source_errors", ss.errors)
    if not errs:
        st.success("No source failed.")
    else:
        st.dataframe(pd.DataFrame([{"source": e.get("source"), "category": e.get("category"), "reason": e.get("reason"),
                                    "stage": e.get("stage")} for e in errs]), hide_index=True, use_container_width=True)
        st.caption("Login walls and CAPTCHAs are reported here and never bypassed.")

# ------------------------------------------------------------------ skill gap
with tab_gap:
    gaps = meta.get("skill_gap", [])
    if not gaps:
        st.info("No missing skills across the top matches.")
    for g in gaps:
        link = f"[{g['resource_title'] or 'free resource'}]({g['resource_url']})" if g.get("resource_url") else "no resource found"
        st.markdown(f"**{g['skill']}**: missing in {g['missing_in']} of the top {g['of_top']} matches · {link}")
    st.caption("Resource links are the top TinySearch result for a free course on that skill, not an endorsement.")

# ------------------------------------------------------------------ compare A vs B
with tab_cmp:
    st.write("Re-scores the **same** postings for two profiles, without new fetches, so the ranking difference is "
             "down to the profile alone.")
    ca, cb = st.columns(2)
    with ca:
        st.markdown("**Profile A** (from the sidebar)")
        st.write(f"Roles: {roles}  \nSkills: {skills}  \nGrad year: {grad_year}")
    with cb:
        st.markdown("**Profile B**")
        roles_b = st.text_input("Roles B", "data analyst intern")
        skills_b = st.text_input("Skills B", "Excel, SQL, Power BI, Statistics")
        grad_b = st.number_input("Grad year B", 2020, 2035, 2026)
    if st.button("Compare", disabled=not ss.session_id):
        a = rescore(profile_payload(roles, skills, degree, grad_year), prefs_payload())
        b = rescore(profile_payload(roles_b, skills_b, degree, grad_b), prefs_payload())
        rank_b = {r["result"]["apply_url"]: i + 1 for i, r in enumerate(b)}
        score_b = {r["result"]["apply_url"]: r["result"]["match_score"] for r in b}
        st.dataframe(pd.DataFrame([{
            "role": r["result"]["role_title"], "company": r["result"]["company"],
            "rank A": i + 1, "score A": r["result"]["match_score"],
            "rank B": rank_b.get(r["result"]["apply_url"]), "score B": score_b.get(r["result"]["apply_url"]),
            "rank change (B - A)": (rank_b.get(r["result"]["apply_url"]) or 0) - (i + 1)} for i, r in enumerate(a)]),
            hide_index=True, use_container_width=True)

# ------------------------------------------------------------------ tracker
with tab_track:
    t = tracker()
    if not t:
        st.info("Use the **Track** selector on any result to save it here (stored locally in data/tracker.json).")
    else:
        st.dataframe(pd.DataFrame(list(t.values())), hide_index=True, use_container_width=True)
