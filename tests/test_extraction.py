"""Grounding: nothing is invented. Values must come from the page text."""
from src.extraction import accept, grounded, heuristic_fields, looks_like_listing, page_to_posting
from src.export import to_result


def test_accept_requires_snippet_on_page():
    page = "Stipend: ₹20,000 per month. Apply by 20 Jan 2027."
    assert accept({"value": "₹20,000 per month", "snippet": "Stipend: ₹20,000 per month"}, page) == "₹20,000 per month"
    assert accept({"value": "₹50,000 per month", "snippet": "Stipend: ₹50,000 per month"}, page) is None  # not on page
    assert accept({"value": "₹99", "snippet": "Stipend: ₹20,000 per month"}, page) is None              # value not in snippet
    assert accept({"value": None, "snippet": None}, page) is None


def test_heuristic_fields_only_copy_page_text(pages):
    checked = 0
    for r in pages["results"]:
        p = page_to_posting(r, "fixture", None)
        if not p:
            continue
        f = heuristic_fields(p)
        for k in ("location", "duration", "stipend", "eligibility", "deadline", "posted_date"):
            if f.get(k):
                assert grounded(f[k], p.description), (k, f[k])
        checked += 1
    assert checked


def test_listing_pages_are_not_treated_as_postings(pages):
    for r in pages["results"]:
        if looks_like_listing(r):
            title = (r.get("title") or "").lower()
            assert any(w in title for w in ("jobs", "careers", "internships", "openings", "roles")) or \
                "/jobs" in (r.get("final_url") or r.get("url") or "")


def test_missing_fields_exported_as_not_stated(postings):
    p = postings[0].model_copy(update={"stipend": None, "deadline": None, "eligibility": None})
    r = to_result(p, "hybrid")
    assert r.stipend == r.deadline == r.eligibility == "not stated"
    assert r.role_title == p.role_title  # exactly as posted
