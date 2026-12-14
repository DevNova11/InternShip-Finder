"""Output schema (spec section E): every exported row has exactly the spec's fields and valid values.

Runs the real rank -> export path on recorded postings and validates every JSON and CSV row it writes.
"""
import asyncio
import json

import pytest

from src import config
from src.export import RESULT_FIELDS, export, to_result, validate_export
from src.models import Result
from src.normalize import normalize_all
from src.profile import Preferences, StudentProfile
from src.rank import rank
from src.skills import expand_roles

SPEC_FIELDS = ["search_mode", "company", "role_title", "source_type", "source_url", "location", "work_mode",
               "duration", "stipend", "eligibility", "skills_required", "deadline", "apply_url", "preferred_source",
               "all_source_urls", "retrieved_at", "match_score", "match_rationale", "status", "confidence"]


def test_result_model_has_exactly_the_spec_fields():
    assert RESULT_FIELDS == SPEC_FIELDS
    assert list(Result.model_fields["match_rationale"].annotation.model_fields) == [
        "matched_skills", "missing_skills", "explanation"]


@pytest.mark.parametrize("mode,expected", [("broad", "discover"), ("companies", "target-company"), ("hybrid", "hybrid")])
def test_every_exported_row_validates(postings, today, tmp_path, monkeypatch, mode, expected):
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path)
    profile = StudentProfile(roles=["SDE intern"], skills=["Python", "SQL"], grad_year=2027)
    profile.role_family = expand_roles(profile.roles)
    ranked, _ = asyncio.run(rank(normalize_all(postings, today), profile, Preferences(), None, today))
    export(ranked, mode, "schema-test", {"search_mode": expected})

    assert validate_export(tmp_path / "schema-test") == []
    rows = json.loads((tmp_path / "schema-test" / "internships.json").read_text(encoding="utf-8"))["results"]
    assert rows and len(rows) == len(ranked)
    for r in rows:
        assert r["search_mode"] == expected
        assert r["work_mode"] in ("on-site", "hybrid", "remote", "not stated")
        assert r["status"] in ("open", "closed", "unverified")
        assert 0 <= r["match_score"] <= 100 and 0 <= r["confidence"] <= 1
        assert r["source_url"] in r["all_source_urls"]
        for k in ("duration", "stipend", "eligibility", "location", "company"):
            assert r[k].strip()  # a value from the page, or the literal "not stated"


def test_absent_fields_are_not_stated_never_guessed(postings):
    p = postings[0].model_copy(update={"stipend": None, "duration": None, "eligibility": None, "deadline": None,
                                       "work_mode": None, "location": None})
    r = to_result(p, "broad")
    assert (r.stipend, r.duration, r.eligibility, r.deadline, r.work_mode, r.location) == ("not stated",) * 6


def test_validator_catches_a_bad_row(postings, today, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path)
    export(normalize_all(postings, today)[:2], "broad", "bad", {})
    path = tmp_path / "bad" / "internships.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["results"][0]["deadline"] = "next Friday"
    data["results"][1]["work_mode"] = "onsite"
    path.write_text(json.dumps(data), encoding="utf-8")
    problems = validate_export(tmp_path / "bad")
    assert any("row 0" in p and "deadline" in p for p in problems)
    assert any("row 1" in p and "work_mode" in p for p in problems)
