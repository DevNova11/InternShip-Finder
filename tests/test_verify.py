"""verify.py rules, checked against recorded re-fetch responses."""
import asyncio

from src.models import Posting
from src.verify import APPLY_LINK_RE, APPLY_TEXT_RE, CLOSED_RE, classify_page, confidence, verify


def _by_url(v):
    return {r["url"]: r for r in v["results"]}, {e["url"]: e for e in v["errors"]}


def test_rules_on_recorded_pages(verify_data):
    res, err = _by_url(verify_data)
    statuses = set()
    for u in verify_data["requested"]:
        status, detail = classify_page(u, res.get(u), err.get(u))
        statuses.add(status)
        r, e = res.get(u), err.get(u)
        if e:
            assert status == ("closed" if e["error"] == "page_not_found" else "unverified")
            continue
        text = r.get("text") or ""
        if CLOSED_RE.search(text[:8000]) or CLOSED_RE.search(r.get("title") or ""):
            assert status == "closed"
        elif status == "open":
            assert APPLY_TEXT_RE.search(text) or any(APPLY_LINK_RE.search(l) for l in r.get("links") or [])
        else:
            assert status == "unverified" and detail
    assert {"open", "closed", "unverified"} <= statuses  # the recording covers all three outcomes


def test_404_is_closed_and_blocked_is_unverified():
    assert classify_page("https://x.example/j/1", None, {"url": "https://x.example/j/1", "error": "page_not_found", "status": 404})[0] == "closed"
    assert classify_page("https://x.example/j/1", None, {"url": "https://x.example/j/1", "error": "bot_blocked"})[0] == "unverified"
    assert classify_page("https://x.example/j/1", None, {"url": "https://x.example/j/1", "error": "timeout"})[0] == "unverified"


def test_redirect_to_job_list_is_closed():
    r = {"url": "https://x.example/careers/jobs/123", "final_url": "https://x.example/careers", "text": "Apply now"}
    assert classify_page(r["url"], r, None)[0] == "closed"


def test_loaded_without_apply_control_is_unverified():
    r = {"url": "https://x.example/j/1", "final_url": "https://x.example/j/1", "text": "About the role. " * 50}
    assert classify_page(r["url"], r, None)[0] == "unverified"


class FakeClient:
    """Replays recorded TinyFetch verify responses."""

    def __init__(self, data):
        self.res, self.err = _by_url(data)

    async def fetch(self, urls, **kw):
        return {"results": [self.res[u] for u in urls if u in self.res],
                "errors": [self.err[u] for u in urls if u in self.err]}


def _posting(url, **kw):
    return Posting(company="Example Co", role_title="Software Intern", apply_url=url, source_url=url,
                   source_type="employer-linked ATS", **kw)


def test_verify_top_n_deadline_and_confidence(verify_data, today):
    urls = verify_data["requested"]
    ps = [_posting(u) for u in urls[:4]]
    ps[0].deadline = "2026-01-01"  # past -> closed regardless of the page
    out = asyncio.run(verify(FakeClient(verify_data), ps, lambda *a, **k: None, today, top_n=2))
    assert out[0].status == "closed" and "deadline" in out[0].status_detail
    assert out[1].status in ("open", "closed", "unverified")
    for p in out[2:]:
        assert p.status == "unverified" and "not re-checked" in p.status_detail
    for p in out:
        assert 0 <= p.confidence <= 1


def test_confidence_formula():
    p = _posting("https://x.example/j/1", location="Remote", work_mode="remote", duration="3 months",
                 stipend="₹10,000/month", eligibility="2027 batch", deadline="2027-01-01", skills_required=["Python"])
    p.components = {"freshness": 5}
    assert confidence(p, verified=True) == round(0.4 * 0.8 + 0.3 + 0.2 + 0.1, 2)
    assert confidence(p, verified=False) == round(0.4 * 0.8 + 0.2 + 0.1, 2)
