"""normalize.py: dates, stipends, durations, locations, merge/dedupe."""
from datetime import date

import pytest

from src.models import Posting
from src.normalize import (merge, normalize_all, normalize_date, normalize_deadline, normalize_locations,
                           parse_duration_months, parse_stipend, same_role)

T = date(2026, 12, 14)


@pytest.mark.parametrize("raw,expected", [
    ("2026-11-06T10:32:55-05:00", "2026-11-06"),
    ("Posted 3 days ago", "2026-12-11"),
    ("Posted Today", "2026-12-14"),
    ("Posted 30+ Days Ago", "2026-11-14"),
    ("yesterday", "2026-12-13"),
    ("2 weeks ago", "2026-11-30"),
    ("25 November 2026", "2026-11-25"),
    ("12 Jan' 27", "2027-01-12"),
    ("05/06/2026", "2026-06-05"),  # day first
    (1786469891368, "2026-08-11"),  # epoch ms
    ("", None), (None, None), ("not a date", None),
])
def test_normalize_date(raw, expected):
    assert normalize_date(raw, T) == expected


def test_deadline_rolling_and_year_rollover():
    assert normalize_deadline("Applications reviewed on a rolling basis", T) == "rolling"
    assert normalize_deadline("15 Jan", T) == "2027-01-15"   # year-less deadline rolls forward
    assert normalize_deadline(None, T) is None                # exported as "not stated", never inferred


@pytest.mark.parametrize("raw,lo,hi,unpaid", [
    ("₹10K–20K/mo (Est.)", 10_000, 20_000, False),
    ("₹40,000.00/mo - ₹60,000.00/mo", 40_000, 60_000, False),
    ("₹15–25K / month", 15_000, 25_000, False),
    ("₹300,000.00/yr - ₹600,000.00/yr", 25_000, 50_000, False),
    ("6 LPA", 50_000, 50_000, False),
    ("INR 18000-30000 MONTHLY", 18_000, 30_000, False),
    ("Unpaid", 0, 0, True),
    ("Paid internship (3–6 months)", None, None, False),  # a duration is not money
    (None, None, None, False),
])
def test_parse_stipend_inr(raw, lo, hi, unpaid):
    assert parse_stipend(raw) == (lo, hi, unpaid)


def test_parse_stipend_foreign_currency_converts():
    lo, hi, _ = parse_stipend("$25/hr")
    assert lo == hi and lo > 25 * 160  # hourly x 160 h, converted to INR


@pytest.mark.parametrize("raw,months", [("3 months", 3), ("3-6 months", 6), ("12 weeks", 2.8), (None, None), ("n/a", None)])
def test_duration(raw, months):
    assert parse_duration_months(raw) == months


def test_locations_canonical():
    assert normalize_locations("Bangalore, Karnataka; Gurgaon") == ["Bengaluru", "Gurugram"]
    assert normalize_locations("India - Bangalore - Karnataka") == ["Bengaluru"]
    assert normalize_locations("Remote (India)") == ["Remote"]
    assert normalize_locations(None) == []


def _variant(p: Posting, **kw) -> Posting:
    q = p.model_copy(deep=True)
    for k, v in kw.items():
        setattr(q, k, v)
    return q


def test_same_role_in_two_cities_becomes_one_card_with_all_links(postings, today):
    base = next(p for p in postings if p.company and p.source_type == "employer-linked ATS")
    other_url = base.source_url.rstrip("/") + "-second-location"
    twin = _variant(base, location="Remote", locations=["Remote"], source_url=other_url, apply_url=other_url,
                    all_source_urls=[other_url], role_title=base.role_title + " (Remote)")
    merged = merge([base, twin])
    assert len(merged) == 1
    card = merged[0]
    assert set(base.all_source_urls) | {other_url} <= set(card.all_source_urls)
    assert "Remote" in card.locations


def test_dedupe_uses_fuzzy_title_and_company(postings):
    p = next(p for p in postings if p.company)
    reordered = " ".join(reversed(p.role_title.split()))
    assert same_role(p, _variant(p, role_title=reordered))                       # token-set ratio >= 85
    assert not same_role(p, _variant(p, company=(p.company or "") + " Other Unit Xyz Group"))
    assert not same_role(p, _variant(p, role_title="Chief Financial Officer"))


def test_preferred_source_is_most_authoritative(postings):
    p = next(p for p in postings if p.company)
    url_p, url_a, url_o = "https://platform.example/x", "https://jobs.lever.co/x/1", "https://careers.example.org/x"
    plat = _variant(p, source_type="job platform", source_url=url_p, all_source_urls=[url_p])
    ats = _variant(p, source_type="employer-linked ATS", source_url=url_a, all_source_urls=[url_a])
    off = _variant(p, source_type="official career site", source_url=url_o, all_source_urls=[url_o])
    card = merge([plat, ats, off])[0]
    assert card.source_type == "official career site"
    assert {url_p, url_a, url_o} <= set(card.all_source_urls)


def test_normalize_all_on_recorded_postings_is_idempotent(postings, today):
    once = normalize_all(postings, today)
    twice = normalize_all(once, today)
    assert len(twice) == len(once) <= len(postings)
    for p in once:
        assert p.deadline in (None, "rolling") or len(p.deadline) == 10
        if p.deadline and p.deadline != "rolling" and p.deadline < today.isoformat():
            assert p.status == "closed"  # expired postings are closed
