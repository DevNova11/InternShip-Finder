"""rank.py: weights, eligibility, prefs-never-filter, semantic matches, different profiles -> different rankings."""
import asyncio
from datetime import date

from src.models import Posting
from src.normalize import normalize_all
from src.profile import Preferences, StudentProfile
from src.rank import MAX, SkillMatcher, label_for, order_missing_by_frequency, rank, role_core, score_posting
from src.skills import expand_roles

T = date(2026, 12, 14)


def prof(**kw) -> StudentProfile:
    p = StudentProfile(**kw)
    p.role_family = expand_roles(p.roles)
    return p


def generic(**kw) -> Posting:
    base = dict(company="Example Co", role_title="Software Engineering Intern", apply_url="https://e.example/j/1",
                source_url="https://e.example/j/1", source_type="employer-linked ATS")
    base.update(kw)
    return Posting(**base)


def test_weights_sum_to_100():
    assert sum(MAX.values()) == 100


def test_scores_bounded_and_components_within_max(postings):
    ps = normalize_all(postings, T)
    p = prof(roles=["SDE intern"], skills=["Python", "SQL"], grad_year=2027)
    for x in [score_posting(q, p, Preferences(), T) for q in ps]:
        assert 0 <= x.match_score <= 100
        for k, v in x.components.items():
            assert 0 <= v <= MAX[k] + 1e-9


def test_required_skills_count_double():
    p = prof(roles=["SDE intern"], skills=["Python"])
    a = score_posting(generic(skills_required=["Python"], skills_nice=["Docker"]), p, Preferences(), T)
    b = score_posting(generic(skills_required=["Docker"], skills_nice=["Python"]), p, Preferences(), T)
    assert a.components["skills"] > b.components["skills"]


def test_related_skill_counts_as_semantic_match():
    p = prof(roles=["ML intern"], skills=["PyTorch"])
    m = SkillMatcher(p)
    by, credit = m.match("Deep Learning")
    assert by == "PyTorch" and 0 < credit < 1


def test_embedding_match_used_when_vectors_given():
    p = prof(roles=["ML intern"], skills=["Keras-like tool"])
    vecs = {"keras-like tool": [1.0, 0.0], "neural nets": [0.99, 0.05]}
    by, _ = SkillMatcher(p, vecs).match("neural nets")
    assert by == "Keras-like tool"


def test_skill_level_increases_credit():
    post = generic(skills_required=["Python"])
    lo = score_posting(post, prof(roles=["SDE intern"], skills=["Python"], skill_levels={"Python": 1}), Preferences(), T)
    hi = score_posting(post, prof(roles=["SDE intern"], skills=["Python"], skill_levels={"Python": 3}), Preferences(), T)
    assert hi.components["skills"] > lo.components["skills"]


def test_eligibility_pass_unclear_fail_with_red_flag():
    post = generic(batch_years=[2027])
    assert score_posting(post, prof(roles=["x intern"], grad_year=2027), Preferences(), T).components["eligibility"] == 15
    assert score_posting(post, prof(roles=["x intern"]), Preferences(), T).components["eligibility"] == 7
    fail = score_posting(post, prof(roles=["x intern"], grad_year=2026), Preferences(), T)
    assert fail.components["eligibility"] == 0 and fail.red_flags


def test_prefs_never_filter_only_badge(postings):
    ps = normalize_all(postings, T)
    p = prof(roles=["SDE intern"], skills=["Python"])
    strict = Preferences(locations=["Nowhere City"], work_mode="onsite", stipend_min=10**7, min_duration_months=24)
    ranked, _ = asyncio.run(rank(ps, p, strict, None, T))
    assert len(ranked) == len(ps)
    assert any(x.below_prefs for x in ranked)


def test_freshness_decay_and_authority():
    p = prof(roles=["SDE intern"])
    new = score_posting(generic(posted_iso="2026-12-12"), p, Preferences(), T).components["freshness"]
    mid = score_posting(generic(posted_iso="2026-11-14"), p, Preferences(), T).components["freshness"]
    old = score_posting(generic(posted_iso="2026-09-01"), p, Preferences(), T).components["freshness"]
    assert new == 5 and 0 < mid < 5 and old == 0
    plat = score_posting(generic(source_type="job platform"), p, Preferences(), T).components["authority"]
    off = score_posting(generic(source_type="official career site"), p, Preferences(), T).components["authority"]
    assert (off, plat) == (5, 2)


def test_not_stated_stipend_duration_is_neutral():
    x = score_posting(generic(), prof(roles=["SDE intern"]), Preferences(stipend_min=10000), T)
    assert x.components["stipend_duration"] == 5


def test_labels():
    assert [label_for(s) for s in (85, 65, 45, 20)] == ["Strong", "Good", "Stretch", "Low"]


def test_role_core_ignores_internship_words():
    assert role_core("SDE Intern - Summer 2027") == role_core("Software Development Engineer Internship")


def test_different_profiles_produce_different_rankings(postings):
    ps = normalize_all(postings, T)
    a = prof(roles=["SDE intern"], skills=["Python", "React", "JavaScript", "Java"], grad_year=2027)
    b = prof(roles=["data analyst intern"], skills=["Excel", "SQL", "Power BI", "Statistics"], grad_year=2026)
    ra, _ = asyncio.run(rank(ps, a, Preferences(), None, T))
    rb, _ = asyncio.run(rank(ps, b, Preferences(), None, T))
    order_a = [x.source_url for x in ra]
    order_b = [x.source_url for x in rb]
    assert order_a != order_b
    # each profile's top result fits its own role better than the other profile's top result does
    assert role_core(ra[0].role_title) != role_core(rb[0].role_title)


def test_missing_skills_ranked_by_frequency():
    ps = [generic(source_url=f"https://e.example/{i}", skills_required=req)
          for i, req in enumerate([["Docker", "Go"], ["Docker"], ["Docker", "Rust"]])]
    scored = [score_posting(p, prof(roles=["SDE intern"]), Preferences(), T) for p in ps]
    freq = order_missing_by_frequency(scored)
    assert freq.most_common(1)[0][0] == "Docker"
    assert scored[0].missing_skills[0] == "Docker"


def test_target_company_priority_boost():
    p = prof(roles=["SDE intern"])
    a = score_posting(generic(from_target=True), p, Preferences(), T)
    b = score_posting(generic(), p, Preferences(), T)
    assert a.match_score == b.match_score and a.priority == b.priority + 10
