"""Edge cases G1, G2, G6 through the real Extractor / discovery code with a stub TinyFish client.

The stub returns minimal synthetic pages on reserved `.invalid` domains (no real company, no real posting) so each
test exercises one decision path: blocked pages are reported and never bypassed, bot-protected pages get one
stealth-profile agent run, listings that need clicks go to TinyAgent with the pagination/filter goal, deadlines that
only appear on detail pages are read from the detail page, and a company whose openings live only on a third-party
ATS board is found through that board.
"""
import asyncio

import pytest

from src.discovery import _discover_company
from src.extraction import AGENT_DETAIL_GOAL, AGENT_LIST_GOAL, Extractor
from src.discovery import Source
from src.profile import SearchRequest


class NoLLM:
    available = False
    calls = 0
    label = "none"


class StubClient:
    """Serves canned TinyFish-shaped responses and records every call."""

    def __init__(self, pages=None, errors=None, agent=None, search=None):
        self.pages, self.errors = pages or {}, errors or {}
        self.agent, self.search_hits = agent or {}, search or {}
        self.fetched, self.agent_calls, self.searches = [], [], []

    async def fetch(self, urls, **kw):
        self.fetched.extend(urls)
        return {"results": [self.pages[u] for u in urls if u in self.pages],
                "errors": [self.errors[u] for u in urls if u in self.errors], "_retrieved_at": "2026-12-14T00:00:00+00:00"}

    async def agent_run(self, url, goal, on_progress=None, stealth=False):
        self.agent_calls.append({"url": url, "goal": goal, "stealth": stealth})
        return self.agent.get(url)

    async def search(self, q, **params):
        self.searches.append((q, params))
        return {"results": self.search_hits.get(q, [])}


def make(client, max_agent_runs=2, allow_agent=True):
    events = []
    req = SearchRequest(profile={"roles": ["software intern"]}, mode="broad", max_agent_runs=max_agent_runs,
                        allow_agent=allow_agent)
    ex = Extractor(client, NoLLM(), req, lambda t, **kw: events.append({"type": t, **kw}))
    return ex, events


def errors_of(events):
    return [e for e in events if e["type"] == "source_error"]


def page(url, title, text, links=None):
    return {"url": url, "final_url": url, "title": title, "text": text, "links": links or []}


# ---------------------------------------------------------------- G1: login / CAPTCHA -> blocked, never bypassed
@pytest.mark.parametrize("title,text,category", [
    ("Security check", "Please verify you are a human to continue.", "captcha"),
    ("Careers", "Please sign in to view this job.", "login"),
])
def test_login_and_captcha_pages_are_reported_not_bypassed(title, text, category):
    url = "https://careers.example.invalid/job/1"
    client = StubClient(pages={url: page(url, title, text)})
    ex, events = make(client)
    asyncio.run(ex.pages([Source("page", "test", url)]))
    errs = errors_of(events)
    assert [e["category"] for e in errs] == [category]
    assert "not bypassed" in errs[0]["reason"]
    assert ex.postings == [] and client.agent_calls == []  # no attempt to get past it


def test_bot_protected_page_gets_one_stealth_run_and_a_wall_is_reported():
    url = "https://jobs.example.invalid/intern-1"
    client = StubClient(errors={url: {"url": url, "error": "bot_blocked"}}, agent={url: {"blocked": "captcha"}})
    ex, events = make(client)
    asyncio.run(ex.pages([Source("page", "test", url)]))
    assert client.agent_calls == [{"url": url, "goal": AGENT_DETAIL_GOAL, "stealth": True}]
    assert "never try to get past it" in AGENT_DETAIL_GOAL
    errs = errors_of(events)
    assert errs and errs[0]["category"] == "captcha" and "not bypassed" in errs[0]["reason"]
    assert ex.postings == []


def test_bot_protected_page_without_agent_budget_is_reported_blocked():
    url = "https://jobs.example.invalid/intern-2"
    client = StubClient(errors={url: {"url": url, "error": "bot_blocked"}})
    ex, events = make(client, allow_agent=False)
    asyncio.run(ex.pages([Source("page", "test", url)]))
    assert client.agent_calls == []
    assert [e["category"] for e in errors_of(events)] == ["blocked"]


# ---------------------------------------------------------------- G6: pagination / filters / detail-only deadlines
LISTING = "https://careers.example.invalid/jobs"
DETAIL = "https://careers.example.invalid/jobs/software-intern-42"


def test_listing_needing_clicks_goes_to_agent_and_deadline_is_read_from_detail_page():
    client = StubClient(
        pages={
            # JS-driven listing: no followable links in the fetched HTML, no deadline on it
            LISTING: page(LISTING, "Jobs", "Search jobs. Filter by team. Load more."),
            DETAIL: page(DETAIL, "Software Intern", "# Software Intern\nThis internship is 6 months.\n"
                                                    "Location: Pune\nApply by: 31 January 2027\n"),
        },
        agent={LISTING: {"listings": [{"role_title": "Software Intern", "location": "Pune", "url": DETAIL},
                                      {"role_title": "Senior Engineer", "location": "Pune",
                                       "url": "https://careers.example.invalid/jobs/senior-7"}]}},
    )
    ex, events = make(client)
    asyncio.run(ex.pages([Source("page", "test", LISTING)]))
    call = client.agent_calls[0]
    assert call["url"] == LISTING and call["goal"] == AGENT_LIST_GOAL and call["stealth"] is False
    for words in ("filter", "next page", "load more"):  # pagination / dropdown filters / infinite scroll
        assert words in AGENT_LIST_GOAL.lower()
    for goal in (AGENT_LIST_GOAL, AGENT_DETAIL_GOAL):  # responsible use: the agent never applies
        assert "never submit any form or application" in goal
    assert DETAIL in client.fetched and "https://careers.example.invalid/jobs/senior-7" not in client.fetched
    assert [p.source_url for p in ex.postings] == [DETAIL]
    asyncio.run(ex.enrich(ex.postings))
    assert ex.postings[0].deadline == "31 January 2027"  # only the detail page states it


def test_listing_needing_clicks_without_agent_budget_is_reported_skipped():
    client = StubClient(pages={LISTING: page(LISTING, "Jobs", "Search jobs. Load more.")})
    ex, events = make(client, max_agent_runs=0)
    asyncio.run(ex.pages([Source("page", "test", LISTING)]))
    assert client.agent_calls == []
    assert [e["category"] for e in errors_of(events)] == ["skipped"]


def test_listing_with_links_is_followed_one_hop_without_agent():
    client = StubClient(pages={
        LISTING: page(LISTING, "Jobs", "Open roles", links=[DETAIL]),
        DETAIL: page(DETAIL, "Software Intern", "# Software Intern\nThis internship is 3 months."),
    })
    ex, _ = make(client)
    asyncio.run(ex.pages([Source("page", "test", LISTING)]))
    assert client.agent_calls == [] and [p.source_url for p in ex.postings] == [DETAIL]


# ---------------------------------------------------------------- G2: openings only on a third-party ATS board
def test_company_listing_only_via_third_party_board_is_found_through_the_board():
    name = "Example Robotics"
    hits = {
        f"{name} intern": [{"url": "https://boards.greenhouse.io/examplerobotics/jobs/123"},
                           {"url": "https://boards.greenhouse.io/unrelatedboard/jobs/9"}],
        f"{name} careers internship": [],
    }
    client = StubClient(search=hits)
    req = SearchRequest(profile={"roles": ["software intern"]}, mode="companies", companies=[name])
    events = []
    sources = asyncio.run(_discover_company(client, name, req, lambda t, **kw: events.append(kw)))
    assert [(s.kind, s.ats.provider, s.ats.token) for s in sources] == [("ats", "greenhouse", "examplerobotics")]
    assert sources[0].ats.job_id is None  # whole board, not just the one posting the search returned
    # the regional search is pinned to the request's country
    assert (f"{name} careers internship", {"location": "IN"}) in client.searches


def test_company_with_no_board_or_careers_page_is_reported_not_found():
    client = StubClient()
    req = SearchRequest(profile={"roles": ["software intern"]}, mode="companies", companies=["Nonexistent Co"])
    events = []
    assert asyncio.run(_discover_company(client, "Nonexistent Co", req, lambda t, **kw: events.append({"type": t, **kw}))) == []
    assert events[-1]["type"] == "source_error" and events[-1]["category"] == "not found"


# ---------------------------------------------------------------- C3: target companies are validated
def test_target_companies_required_and_validated():
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match="target companies are required"):
        SearchRequest(profile={"roles": ["x intern"]}, mode="hybrid")
    with pytest.raises(ValidationError, match="not a company name or careers URL"):
        SearchRequest(profile={"roles": ["x intern"]}, mode="companies", companies=["???"])
    r = SearchRequest(profile={"roles": ["x intern"]}, mode="target-company", companies="Acme\ncareers.example.invalid/jobs")
    assert r.mode == "companies" and r.companies == ["Acme", "https://careers.example.invalid/jobs"]
    assert SearchRequest(profile={"roles": ["x intern"]}, mode="discover").mode == "broad"


# ---------------------------------------------------------------- provenance found by the live audit (H4)
def test_title_label_residue_is_removed_but_wording_kept():
    from src.extraction import clean_title
    assert clean_title("* Title: Software Engineering Intern - (Client / Mobile)") == \
        "Software Engineering Intern - (Client / Mobile)"
    assert clean_title("Data Analyst Intern") == "Data Analyst Intern"


def test_page_on_unknown_domain_without_an_employer_is_not_called_official():
    from src.extraction import page_to_posting
    url = "https://listings.example.invalid/some-co-is-hiring-123/"
    p = page_to_posting(page(url, "Some Co is Hiring for Software Engineer Intern",
                             "Software Engineer Intern. This internship is 6 months."), "test", None)
    assert p.company == "Some Co" and p.role_title == "Software Engineer Intern"
    assert p.source_type == "job platform"  # domain does not belong to the employer named on the page


def test_lever_salary_interval_is_readable():
    import asyncio as _a
    from src.ats import AtsRef, _lever

    class C:
        async def get_json(self, url, params=None):
            return [{"text": "Software Intern", "hostedUrl": "https://jobs.lever.co/x/1", "categories": {},
                     "salaryRange": {"currency": "INR", "min": 300000, "max": 600000, "interval": "per-year-salary"}}]
    [p] = _a.run(_lever(C(), AtsRef("lever", "x", None), None))
    assert p.stipend == "INR 300000-600000 per year"
