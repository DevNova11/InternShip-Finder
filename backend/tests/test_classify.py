"""Internship classifier: title variants, full-time drops, ambiguous cases."""
import pytest

from src.classify import classify, is_intern_title
from src.extraction import page_to_posting


@pytest.mark.parametrize("title", [
    "Software Engineering Intern", "Graduate Engineer Trainee", "Summer Analyst 2027", "Apprentice - Data",
    "Co-op, Firmware", "Working Student Backend", "Industrial Training - Mechanical", "Summer 2027 - Software Engineering",
    "Data Science Internship", "Trainee - Finance Operations",
])
def test_title_variants_kept(title):
    v = classify(title, "")
    assert v.keep and "title" in v.reason


@pytest.mark.parametrize("title", ["Internship Program Manager", "Manager, Internship Programs",
                                   "Recruiter for University Interns"])
def test_roles_that_manage_interns_dropped(title):
    v = classify(title, "")
    assert not v.keep and v.reason


def test_full_time_with_experience_dropped():
    v = classify("Backend Engineer", "Full-time role. 3+ years of experience with distributed systems.")
    assert not v.keep and "3+ years" in v.reason


def test_full_time_role_that_only_mentions_interns_dropped():
    v = classify("Senior Data Engineer", "You will mentor our summer interns and own pipelines. Full-time.")
    assert not v.keep


def test_description_self_internship_kept():
    v = classify("Research Assistant", "This internship runs for 6 months with a monthly stipend.")
    assert v.keep and not v.ambiguous


def test_short_fixed_duration_kept():
    assert classify("Research Assistant", "Project role.", duration_months=6).keep


def test_ambiguous_is_flagged_not_silently_dropped():
    v = classify("Engineer", "Open to interns and graduates.")
    assert v.keep and v.ambiguous


def test_recorded_ats_board_titles(board):
    """Every title the feed filter keeps has internship wording; the rest do not."""
    jobs = board["data"]["jobs"]
    kept = [j["title"] for j in jobs if is_intern_title(j["title"])]
    dropped = [j["title"] for j in jobs if not is_intern_title(j["title"])]
    assert kept and dropped
    for t in kept:
        assert classify(t, "").keep
    for t in dropped:
        assert not classify(t, "").keep


def test_recorded_pages_get_a_reason(pages):
    """Each recorded detail page either yields a posting with a classifier reason or is rejected."""
    seen = 0
    for r in pages["results"]:
        p = page_to_posting(r, "fixture", None)
        if p is None:
            continue
        v = classify(p.role_title, p.description)
        assert v.reason
        seen += 1
    assert seen > 0
