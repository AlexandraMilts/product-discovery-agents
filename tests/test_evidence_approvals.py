from datetime import timedelta

import pytest

from discovery_team.approvals import Approvals, Card, CardRefused, NotApproved
from discovery_team.evidence import Evidence, Rejected
from discovery_team.limits import Counters, LimitReached
from discovery_team.store import Project
from tests.helpers import cfg

PAGE = "Pro plan: 12 dollars a month, billed yearly.  Free plan: 3 projects."


@pytest.fixture
def ev(tmp_path):
    root = tmp_path / "p"; root.mkdir()
    e = Evidence(Project(root))
    yield e
    e.close()


def fact(ev, snap, **over):
    base = dict(kind="vendor_claim", statement="The Pro plan costs 12 dollars a month.", subject="Acme",
                snapshot=snap, excerpt="Pro plan: 12 dollars a month", published="2026-05-01",
                agent="competitor_researcher", pass_no=1)
    base.update(over)
    return ev.save_fact(**base)


def test_a_good_fact_is_saved_with_its_proof(ev):
    snap = ev.save_snapshot("https://x.invalid/pricing", PAGE, "pricing")
    fid = fact(ev, snap)
    row = ev.fact(fid)
    assert row["address"] == "https://x.invalid/pricing" and row["sha256"] and row["excerpt"]
    assert ev.audit() == []


@pytest.mark.parametrize("over,why", [
    (dict(excerpt="Pro plan: 99 dollars"), "not in the saved copy"),
    (dict(excerpt=""), "empty"),
    (dict(statement="The Pro plan costs 15 dollars a month."), "number 15"),
    (dict(kind="rumour"), "must be one of"),
    (dict(subject=" "), "company or problem"),
    (dict(snapshot=""), "saved copy"),
    (dict(snapshot="Snope"), "no saved copy"),
    (dict(published="last year"), "YYYY-MM-DD"),
    (dict(statement="It is cheap. It is also fast."), "one short sentence"),
    (dict(source_type="model_knowledge"), "own knowledge"),
    (dict(strength="strong"), "full_page or excerpt_only"),
])
def test_bad_facts_are_rejected(ev, over, why):
    snap = ev.save_snapshot("https://x.invalid/pricing", PAGE, "pricing")
    over = dict(over)
    snapshot = over.pop("snapshot", snap)
    with pytest.raises(Rejected, match=why):
        fact(ev, snapshot, **over)
    assert ev.facts() == []


def test_spaces_do_not_matter_when_matching_an_excerpt(ev):
    snap = ev.save_snapshot("https://x.invalid/p", PAGE, "pricing")
    fact(ev, snap, excerpt="Pro   plan:\n12 dollars  a month")


def test_a_search_result_fact_must_be_marked_excerpt_only(ev):
    snap = ev.save_snapshot("https://x.invalid/s", PAGE, "search_result")
    with pytest.raises(Rejected, match="excerpt_only"):
        fact(ev, snap)
    assert ev.fact(fact(ev, snap, strength="excerpt_only"))["strength"] == "excerpt_only"


def test_a_saved_copy_that_was_edited_later_is_caught(ev):
    snap = ev.save_snapshot("https://x.invalid/p", PAGE, "pricing")
    fid = fact(ev, snap)
    ev.project.path(f"snapshots/{snap}.txt").write_text("changed")
    assert any(fid in p for p in ev.audit())
    with pytest.raises(Rejected, match="fingerprint"):
        fact(ev, snap)


def test_conclusions_must_rest_on_real_facts(ev):
    snap = ev.save_snapshot("https://x.invalid/p", PAGE, "pricing")
    fid = fact(ev, snap)
    with pytest.raises(Rejected, match="does not exist"):
        ev.save_opinion(kind="conclusion", text="Cheap.", subject="Acme", fact_ids=["F9999"], agent="a", pass_no=1)
    with pytest.raises(Rejected, match="must list the facts"):
        ev.save_opinion(kind="interpretation", text="Cheap.", subject="Acme", fact_ids=[], agent="a", pass_no=1)
    ev.save_opinion(kind="assumption", text="Buyers care about price.", subject="Acme", fact_ids=[], agent="a", pass_no=1)
    ev.save_opinion(kind="conclusion", text="Cheap.", subject="Acme", fact_ids=[fid], agent="a", pass_no=1)


def test_weak_evidence_is_flagged(ev):
    old = ev.save_snapshot("https://x.invalid/old", PAGE, "pricing")
    f_old = fact(ev, old, published="2020-01-01")
    f_unknown = fact(ev, old, published="unknown")
    f_new = fact(ev, old, published="2026-12-01")
    assert ev.weakness(ev.fact(f_old)) == ["older than 24 months"]
    assert ev.weakness(ev.fact(f_unknown)) == ["undated"]
    assert ev.weakness(ev.fact(f_new)) == []


def test_people_are_counted_by_salted_hash_not_name(ev):
    a, b = ev.person_hash("Jane_D"), ev.person_hash("  jane_d ")
    assert a == b and "jane" not in a and a != ev.person_hash("other")


def test_csv_export_lists_facts_and_opinions(ev):
    snap = ev.save_snapshot("https://x.invalid/p", PAGE, "pricing")
    fact(ev, snap)
    ev.export_csv()
    assert "F0001" in ev.project.path("evidence.csv").read_text(encoding="utf-8")


# ---- approvals -------------------------------------------------------------
class Clock:
    def __init__(self): self.t = 1_800_000_000.0
    def __call__(self): return self.t


@pytest.fixture
def ap(tmp_path):
    root = tmp_path / "p"; root.mkdir()
    clock = Clock()
    project = Project(root, clock=clock)
    e = Evidence(project)
    snap = e.save_snapshot("https://acme.invalid/terms", "Terms. You may not use the service to benchmark.", "docs")
    a = Approvals(project, Counters(project, cfg()["limits"]), e, 24)
    a.snap, a.clock = snap, clock
    yield a
    e.close()


def card(ap, **over):
    base = dict(company="Acme", kind="sign_up", what="Sign up for the free plan", why="See onboarding",
                gaps=["onboarding"], actions=["submit_signup", "read_confirmation_email"],
                domains=["acme.invalid"], fields={"name": "Pat Example", "email": "inbox@example.invalid"},
                uses_persona=True, needs_payment_details=False, terms_snapshot=ap.snap,
                terms_excerpt="Terms. You may not use the service", terms_bans=[], trial_length="14 days",
                at_end="Account closes")
    base.update(over)
    return Card(**base)


VALUES = {"name": "Pat Example", "email": "inbox@example.invalid"}


def test_an_agent_can_queue_a_card_but_nothing_works_until_the_owner_says_yes(ap):
    cid = ap.request(card(ap))
    with pytest.raises(NotApproved, match="has not said yes"):
        ap.spend("Acme", "submit_signup", VALUES)
    assert ap.decide(cid, "yes") == "yes"
    ap.spend("Acme", "submit_signup", VALUES)


def test_asking_twice_gives_the_same_card(ap):
    assert ap.request(card(ap)) == ap.request(card(ap))


def test_an_approval_works_once_per_action(ap):
    ap.decide(ap.request(card(ap)), "yes")
    ap.spend("Acme", "submit_signup", VALUES)
    with pytest.raises(NotApproved, match="already used"):
        ap.spend("Acme", "submit_signup", VALUES)
    ap.spend("Acme", "read_confirmation_email", {})  # a different listed action still works once


def test_an_approval_is_for_one_vendor_and_the_exact_values(ap):
    ap.decide(ap.request(card(ap)), "yes")
    with pytest.raises(NotApproved):
        ap.spend("Other Co", "submit_signup", VALUES)
    with pytest.raises(NotApproved, match="not the ones"):
        ap.spend("Acme", "submit_signup", {**VALUES, "email": "someone@else.invalid"})
    with pytest.raises(NotApproved):
        ap.spend("Acme", "open_confirmation_link", {})  # not on the card


def test_an_approval_expires_after_24_hours(ap):
    ap.decide(ap.request(card(ap)), "yes")
    ap.clock.t += 24 * 3600 + 1
    with pytest.raises(NotApproved, match="expired"):
        ap.spend("Acme", "submit_signup", VALUES)


def test_a_changed_card_needs_a_new_approval(ap):
    first = ap.request(card(ap)); ap.decide(first, "yes")
    second = ap.request(card(ap, fields={"name": "Pat Example", "email": "other@example.invalid"}))
    assert second != first
    with pytest.raises(NotApproved):
        ap.spend("Acme", "submit_signup", {"name": "Pat Example", "email": "other@example.invalid"})


def test_editing_an_approved_card_in_the_file_breaks_the_approval(ap):
    cid = ap.request(card(ap)); ap.decide(cid, "yes")
    path = ap.project.path("approvals.jsonl")
    path.write_text(path.read_text(encoding="utf-8").replace("inbox@example.invalid", "me@real.invalid", 1), encoding="utf-8")
    with pytest.raises(NotApproved):
        ap.spend("Acme", "submit_signup", {"name": "Pat Example", "email": "me@real.invalid"})


def test_a_ban_in_the_terms_means_skip_unless_the_owner_overrides(ap):
    cid = ap.request(card(ap, terms_bans=["You may not use the service to benchmark."]))
    assert ap.decide(cid, "yes") == "no"
    with pytest.raises(NotApproved):
        ap.spend("Acme", "submit_signup", VALUES)
    cid2 = ap.request(card(ap, terms_bans=["You may not use the service to benchmark."], why="again"))
    assert ap.decide(cid2, "override") == "yes"
    ap.spend("Acme", "submit_signup", VALUES)


def test_an_answered_card_cannot_be_answered_again(ap):
    cid = ap.request(card(ap)); ap.decide(cid, "no")
    with pytest.raises(NotApproved):
        ap.decide(cid, "yes")


@pytest.mark.parametrize("over,why", [
    (dict(needs_payment_details=True), "Payment"),
    (dict(fields={"credit card number": "4242"}), "Payment"),
    (dict(kind="send_email", actions=["send_email"], fields={"to": "a@b.invalid", "subject": "s", "body": "b"}), "persona"),
    (dict(fields={"name": "Pat", "phone": "555"}), "phone"),
    (dict(fields={"name": "{{owner.name}}"}, uses_persona=False), "identity card"),
    (dict(kind="identity", fields={"name": "Pat"}, uses_persona=False), "identity card"),
    (dict(kind="identity", fields={"name": "{{owner.name}}"}, uses_persona=True), "mix"),
    (dict(kind="send_email", actions=["send_email"], fields={"to": "a@b.invalid"}, uses_persona=False), "exact address"),
    (dict(actions=["send_email"]), "can't cover"),
    (dict(terms_excerpt="Not in the terms at all"), "terms were not read"),
    (dict(terms_snapshot="Snope"), "terms were not read"),
])
def test_cards_that_break_a_hard_rule_are_refused_before_the_owner_sees_them(ap, over, why):
    with pytest.raises(CardRefused, match=why):
        ap.request(card(ap, **over))
    assert ap.waiting() == []


def test_after_a_no_to_identity_the_persona_is_never_a_fallback(ap):
    cid = ap.request(card(ap, kind="identity", fields={"name": "{{owner.name}}"}, uses_persona=False))
    ap.decide(cid, "no")
    with pytest.raises(CardRefused, match="not used instead"):
        ap.request(card(ap))


def test_at_most_three_cards_per_company(ap):
    for i in range(3):
        ap.request(card(ap, why=f"reason {i}"))
    with pytest.raises(LimitReached):
        ap.request(card(ap, why="one more"))


# ---- the real meaning of a fact's label ---------------------------------------------------------------------------
@pytest.mark.parametrize("source,kind,allowed", [
    ("pricing", "observed", False), ("product_site", "observed", False), ("docs", "observed", False),
    ("product_demo", "observed", True), ("trial_session", "observed", True), ("test_log", "observed", True),
    ("product_site", "user_report", False), ("pricing", "user_report", False), ("product_demo", "user_report", False),
    ("forum", "user_report", True), ("reviews", "user_report", True), ("app_store", "user_report", True),
    ("product_site", "vendor_claim", True), ("forum", "vendor_claim", True),
])
def test_observed_means_seen_in_a_product_and_a_vendors_own_reviews_are_vendor_claims(ev, source, kind, allowed):
    snap = ev.save_snapshot(f"https://x.invalid/{source}", PAGE, source)
    if allowed:
        assert fact(ev, snap, kind=kind)
    else:
        with pytest.raises(Rejected):
            fact(ev, snap, kind=kind)
