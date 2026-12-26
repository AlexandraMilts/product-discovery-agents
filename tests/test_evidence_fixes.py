"""Free tests (a real Chrome window, hidden, on made-up local pages; no AI, no internet) for five evidence rules:
settled pictures, visible-only text, one picture and copy per action, the customer researcher's limits, and search counts."""
import asyncio
import json
import threading
import time

import pytest

from discovery_team import real_agents
from discovery_team.agents import CallSpec
from discovery_team.browser import BrowserSession, visible_text
from discovery_team.evidence import Evidence
from discovery_team.real_agents import RealResearchers
from discovery_team.store import Project
from testworld.server import TestWorld
from tests.helpers import cfg

SETTINGS = {"seconds_between_pages": 0, "respect_robots": True, "page_chars_for_model": 12000}


class Loop:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    loop = Loop()
    root = tmp_path_factory.mktemp("fixes") / "p"
    root.mkdir()
    project = Project(root)
    evidence = Evidence(project)
    with TestWorld() as world:
        session = BrowserSession(project, evidence, SETTINGS, cfg()["limits"], None, headless=True, allow_local=True)
        yield type("Env", (), dict(loop=loop, world=world, project=project, evidence=evidence, session=session, root=root))
        loop.run(session.close_all())
    evidence.close()


def opened(env, path, company="Acme", **kw):
    return env.loop.run(env.session.open_page(company, env.world.origin + path, **kw))


def window(env, company):
    return env.loop.run(env.session._window(company))[1]


# ---- 1. the picture is taken when the screen has stopped changing ------------------------------------------------
def test_the_picture_waits_until_the_screen_stops_changing(env):
    page = opened(env, "/settling", company="Settle1")
    assert page.ok and "Ready: the plan is loaded" in page.text          # not the 'Loading' moment
    later = env.loop.run(window(env, "Settle1").screenshot(type="jpeg", quality=55, full_page=False))
    assert page.image == later                                           # what was saved is what the settled screen looks like
    assert (env.root / page.screenshot).read_bytes() == page.image


def test_a_still_page_takes_exactly_two_identical_pictures(env):
    opened(env, "/docs", company="Settle2")
    win, count, original = window(env, "Settle2"), [0], None
    original = win.screenshot

    async def counting(**kw):
        count[0] += 1
        return await original(**kw)
    win.screenshot = counting
    try:
        page = env.loop.run(env.session.view_page("Settle2"))
    finally:
        win.screenshot = original
    assert page.ok and count[0] == 2 and "still changing" not in page.note


def test_a_screen_that_never_stops_changing_is_taken_after_the_time_limit_and_says_so(env, monkeypatch):
    assert BrowserSession.SETTLE_SECONDS == 6.0                           # the real limit is 6 seconds
    monkeypatch.setattr(BrowserSession, "SETTLE_SECONDS", 1.5)            # shortened here so the test is quick
    started = time.monotonic()
    page = opened(env, "/never-still", company="Settle3")
    took = time.monotonic() - started
    assert page.ok and 1.4 <= took < 6 and "still changing" in page.note and page.image


# ---- 2. only text a person can see ---------------------------------------------------------------------------------
def test_hidden_transparent_clipped_and_off_page_text_is_left_out(env):
    page = opened(env, "/mixed-text", company="Visible1")
    raw = env.loop.run(window(env, "Visible1").inner_text("body"))
    assert "GONE-opacity-zero" in raw and "GONE-off-the-page-left" in raw     # the old way read all of it
    assert "GONE" not in page.text                                            # the new way reads none of it
    saved = env.evidence._snapshot_text(page.snapshot_id)[0]
    assert "GONE" not in saved
    for shown in ("Visible heading", "Plainly visible words", "FAR-below-the-window but on the page", "Shown"):
        assert shown in saved                                                 # what a visitor can read stays
    assert "Line one\nLine two" in saved and "Joined bold words" in saved


def test_only_what_is_in_the_window_can_be_observed_in_a_tour(env):
    first = opened(env, "/demo-steps", company="Tour1")
    assert first.source_type == "product_site" and "BELOW-the-fold" in first.text   # an ordinary page keeps the whole page
    for _ in range(3):
        last = env.loop.run(env.session.click("Tour1", "#nx"))
    assert last.source_type == "product_demo"
    saved = env.evidence._snapshot_text(last.snapshot_id)[0]
    assert "Screen 4: a finding is shown" in saved
    assert "BELOW-the-fold" not in saved and "HIDDEN-stale-step" not in saved
    for excerpt in ("BELOW-the-fold note in the demo", "HIDDEN-stale-step: an old screen kept off to the side"):
        with pytest.raises(Exception, match="not in the saved copy"):
            env.evidence.save_fact(kind="observed", statement="The demo says this.", subject="Tour1", snapshot=last.snapshot_id,
                                   excerpt=excerpt, agent="t", pass_no=1, published="2026-12-26")
    assert env.evidence.save_fact(kind="observed", statement="The demo shows a finding.", subject="Tour1",
                                  snapshot=last.snapshot_id, excerpt="a finding is shown", agent="t", pass_no=1, published="2026-12-26")


def test_a_frame_that_is_hidden_is_not_read(env):
    opened(env, "/frame-host", company="Frames1")
    win = window(env, "Frames1")
    assert "Frame step 1" in env.loop.run(visible_text(win))
    env.loop.run(win.evaluate("document.getElementById('tour').style.display = 'none'"))
    assert "Frame step 1" not in env.loop.run(visible_text(win))


# ---- 3. every action keeps its own picture and saved copy -----------------------------------------------------------------
def test_every_action_gets_its_own_picture_and_saved_copy_and_nothing_is_overwritten(env):
    first = opened(env, "/docs", company="Own1")
    picture_before = (env.root / first.screenshot).read_bytes()
    again = opened(env, "/docs", company="Own1", )       # the very same page, the very same words
    viewed = env.loop.run(env.session.view_page("Own1"))
    scrolled = env.loop.run(env.session.scroll("Own1", 10))
    ids = [first.snapshot_id, again.snapshot_id, viewed.snapshot_id, scrolled.snapshot_id]
    assert len(set(ids)) == 4
    for page in (first, again, viewed, scrolled):
        assert (env.root / page.screenshot).exists() and (env.root / f"snapshots/{page.snapshot_id}.txt").exists()
        assert env.evidence._snapshot_text(page.snapshot_id)               # each copy still matches its fingerprint
    assert len({p.screenshot for p in (first, again, viewed, scrolled)}) == 4
    assert (env.root / first.screenshot).read_bytes() == picture_before   # the first picture was not touched


def test_reading_on_in_a_long_page_is_not_a_new_action(env):
    env.session.chars = 20
    try:
        one = opened(env, "/docs", company="Own2")
        two = opened(env, "/docs", company="Own2", start=20)
        assert one.snapshot_id == two.snapshot_id and one.screenshot == two.screenshot
    finally:
        env.session.chars = 12000


def test_the_same_words_saved_twice_get_two_ids_only_when_asked(env):
    a = env.evidence.save_snapshot("https://a.example/x", "same words", "product_site")
    b = env.evidence.save_snapshot("https://a.example/x", "same words", "product_site")
    c = env.evidence.save_snapshot("https://a.example/x", "same words", "product_site", unique=True)
    assert a == b and c != a and c.startswith(a + "-")


# ---- 4. the customer researcher never reads the studied company's own site --------------------------------------------------
@pytest.fixture()
def customer(env):
    env.session.use_robots = False
    env.evidence.save_snapshot(env.world.origin + "/pricing", "Studied company pricing page.", "pricing")
    session = BrowserSession(env.project, env.evidence, SETTINGS, cfg()["limits"], None, headless=True, allow_local=True,
                             third_party_only=True, studied_names=["Brightloaf", "Hi"])
    session.use_robots = False
    yield session
    env.loop.run(session.close_all())
    env.session.use_robots = True


def hits(env, path):
    return len([h for h in env.world.hits if h[2] == path])


def test_the_customer_researcher_reads_a_forum_but_not_the_studied_companys_own_pages(env, customer):
    forum = env.loop.run(customer.open_page("Cust1", env.world.other_origin + "/forum/thread-1"))
    assert forum.ok and forum.source_type == "forum"
    before = hits(env, "/pricing")
    own = env.loop.run(customer.open_page("Cust1", env.world.origin + "/pricing"))
    assert not own.ok and "own website" in own.blocked and hits(env, "/pricing") == before   # never even requested


def test_a_link_from_a_forum_to_the_companys_site_is_not_followed(env, customer):
    env.loop.run(customer.open_page("Cust2", env.world.other_origin + "/forum/thread-1"))
    before = hits(env, "/pricing")
    result = env.loop.run(customer.click("Cust2", "#vendor"))
    assert not result.ok and hits(env, "/pricing") == before


def test_any_page_that_is_not_a_review_forum_or_app_store_is_refused(env, customer):
    count = env.evidence.db.execute("select count(*) from snapshots").fetchone()[0]
    for path in ("/docs", "/changelog", "/demo-steps", "/"):
        page = env.loop.run(customer.open_page("Cust3", env.world.other_origin + path))
        assert not page.ok and "review site, forum or app store" in page.blocked
    assert env.evidence.db.execute("select count(*) from snapshots").fetchone()[0] == count


def test_a_company_name_in_the_address_marks_it_as_the_companys_own_site(env, customer):
    for url in ("https://help.brightloaf.example/x", "https://get-brightloaf.com/", "https://brightloaf.zendesk.com/a"):
        assert customer._own_site_problem(url)
    for url in ("https://www.g2.com/products/other/reviews", "https://news.ycombinator.com/item?id=1", "https://hi.example/"):
        assert customer._own_site_problem(url) is None        # a name under 4 letters is too short to match on


def test_the_other_researchers_are_not_limited_this_way(env):
    env.evidence.save_snapshot(env.world.origin + "/pricing", "Studied company pricing page.", "pricing")
    assert opened(env, "/pricing", company="Comp1").ok


def test_the_customer_job_says_reviews_forums_and_app_stores_only():
    job = real_agents.JOBS["customer_researcher"]
    assert "review sites, forums and app stores" in job and "help centres and changelogs" not in job
    assert "Never open the studied companies' own websites" in job


# ---- 5. web searches are counted per call ----------------------------------------------------------------------------------
def run_hook(fn, name, args):
    return asyncio.run(fn({"tool_name": name, "tool_input": args}, "id", None))


def test_each_allowed_web_search_is_counted_and_denied_ones_are_not():
    state = {"denied": 0, "tool_calls": 0, "allow_local": False, "allowed": real_agents.ALLOWED}
    fn = RealResearchers._hook(state)
    assert run_hook(fn, "WebSearch", {"query": "team planning reviews"}) == {}
    assert run_hook(fn, "WebSearch", {"query": "planning tools forum"}) == {}
    assert run_hook(fn, "WebSearch", {"query": "planning on reddit"})["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert run_hook(fn, "mcp__r__open_page", {"url": "https://example.com/a"}) == {}
    assert state["searches"] == 2 and state["denied"] == 1 and state["tool_calls"] == 4


def test_the_number_of_searches_is_written_to_tool_stats(env, monkeypatch):
    """The whole call is run with a stand-in for the AI service (no AI, no money) that makes two searches."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
    from discovery_team import auth

    async def fake_query(prompt, options):
        hook = options.hooks["PreToolUse"][0].hooks[0]
        for q in ("alpha reviews", "beta forum"):
            await hook({"tool_name": "WebSearch", "tool_input": {"query": q}}, "id", None)
        yield AssistantMessage(content=[TextBlock(text='{"candidates": ["one"], "gaps": []}')], model="m")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s",
                            total_cost_usd=0.0, stop_reason="end_turn")

    monkeypatch.setattr(real_agents, "query", fake_query)
    monkeypatch.setattr(auth, "sdk_env", lambda cfg: {})
    monkeypatch.setattr(auth, "check_first_message", lambda *a, **k: None)
    monkeypatch.setattr(auth, "check_tools", lambda *a, **k: None)
    spec = CallSpec(role="customer_researcher", step="pass1", model="m", cap_usd=1, max_turns=5, timeout_s=30,
                    input={"pass": 1}, evidence=env.evidence, project=env.project)
    result = RealResearchers(headless=True, allow_local=True).run(spec)
    assert result.output["candidates"] == ["one"] and result.output["stats"]["searches"] == 2
    last = env.project.read_jsonl("tool_stats.jsonl")[-1]
    assert last["role"] == "customer_researcher" and last["searches"] == 2


# ---- the accepted kind of source is remembered after a scroll, a read-on or a click -----------------------------------
def test_an_unlisted_forum_stays_accepted_through_scroll_read_on_and_a_click_to_a_second_thread(env, customer):
    start = env.world.other_origin + "/boards/thread-1"
    first = env.loop.run(customer.open_page("Cust9", start, "forum"))
    assert first.ok and first.source_type == "forum"
    scrolled = env.loop.run(customer.scroll("Cust9", 600))
    assert scrolled.ok and scrolled.source_type == "forum"
    customer.chars = 50
    try:
        more = env.loop.run(customer.view_page("Cust9", 50))
    finally:
        customer.chars = 12000
    assert more.ok and more.source_type == "forum"
    second = env.loop.run(customer.click("Cust9", "#second"))
    assert second.ok and second.source_type == "forum" and "Thread two" in second.text   # another page on the same site
    assert "boards/thread-2" in second.url


def test_a_label_the_agent_gave_is_not_trusted_on_the_studied_companys_own_site(env, customer):
    page = env.loop.run(customer.open_page("Cust10", env.world.origin + "/boards/thread-1", "forum"))
    assert not page.ok and "own website" in page.blocked            # the company's site stays refused whatever it is called


def test_without_a_label_an_unlisted_page_is_still_refused_for_the_customer_researcher(env, customer):
    page = env.loop.run(customer.open_page("Cust11", env.world.other_origin + "/boards/thread-1"))
    assert not page.ok and "review site, forum or app store" in page.blocked


# ---- pop-ups: close one safely, and text under one is not 'observed' ------------------------------------------------------
def tour_with_popup(env, company, mode):
    opened(env, f"/popup-tour?mode={mode}", company=company)
    for _ in range(3):
        last = env.loop.run(env.session.click(company, "#nx"))
    return last


def nothing_was_sent(env):
    return not any(p == "/subscribe" for p, _ in env.world.posts) and not any(h[2] == "/subscribe" for h in env.world.hits)


def test_text_under_a_popup_is_not_counted_as_seen_in_a_tour(env):
    last = tour_with_popup(env, "Pop1", "x")
    assert last.source_type == "product_demo"
    saved = env.evidence._snapshot_text(last.snapshot_id)[0]
    assert "ABOVE-the-popup line" in saved and "COVERED-by-the-popup line" not in saved
    with pytest.raises(Exception, match="not in the saved copy"):
        env.evidence.save_fact(kind="observed", statement="The tour shows a line.", subject="Pop1", snapshot=last.snapshot_id,
                               excerpt="COVERED-by-the-popup line", agent="t", pass_no=1, published="2026-12-26")


def test_close_popup_clicks_the_close_button_and_the_covered_text_then_counts(env):
    tour_with_popup(env, "Pop2", "x")
    page = env.loop.run(env.session.close_popup("Pop2"))
    assert page.ok and "Closed a pop-up with its 'Close' button" in page.note
    saved = env.evidence._snapshot_text(page.snapshot_id)[0]
    assert "COVERED-by-the-popup line" in saved and "POPUP-offer" not in saved
    assert nothing_was_sent(env)


def test_close_popup_presses_escape_when_there_is_no_close_button(env):
    tour_with_popup(env, "Pop3", "escape")
    page = env.loop.run(env.session.close_popup("Pop3"))
    assert "Pressed Escape" in page.note and "POPUP-offer" not in page.text and "COVERED-by-the-popup line" in page.text
    assert nothing_was_sent(env)


def test_close_popup_closes_a_floating_frame_with_its_close_button(env):
    tour_with_popup(env, "Pop4", "frame")
    page = env.loop.run(env.session.close_popup("Pop4"))
    assert "Closed a pop-up with its 'Close' button" in page.note and "FRAME-offer" not in page.text
    assert nothing_was_sent(env)


def test_a_popup_that_cannot_be_closed_safely_is_left_alone_and_nothing_is_filled_in_or_sent(env):
    tour_with_popup(env, "Pop5", "stuck")
    page = env.loop.run(env.session.close_popup("Pop5"))
    win = window(env, "Pop5")
    assert "Pressed Escape" in page.note and "may still be covering" in page.note      # tried the safe key, then said so
    assert env.loop.run(win.input_value("#em")) == "" and nothing_was_sent(env)         # the email box is empty; nothing was sent
    assert "COVERED-by-the-popup line" not in env.evidence._snapshot_text(page.snapshot_id)[0]


def test_without_a_popup_nothing_is_pressed_or_clicked(env):
    opened(env, "/docs", company="Pop6")
    page = env.loop.run(env.session.close_popup("Pop6"))
    assert page.ok and "No pop-up was found" in page.note


def test_a_close_button_inside_a_form_or_a_link_that_leaves_the_page_is_never_used(env):
    opened(env, "/docs", company="Pop7")
    win = window(env, "Pop7")
    env.loop.run(win.evaluate("""() => { document.body.insertAdjacentHTML('beforeend',
      "<div style='position:fixed;left:0;right:0;bottom:0;height:60%;background:#fff;z-index:99'>"
      + "<form action='/subscribe' method='post'><button type='submit' aria-label='Close'>Close</button></form>"
      + "<a href='/subscribe' aria-label='Close'>Close</a></div>"); }"""))
    page = env.loop.run(env.session.close_popup("Pop7"))
    assert "Pressed Escape" in page.note and nothing_was_sent(env)


def test_the_close_popup_tool_is_handed_to_the_researchers():
    assert "close_popup" in real_agents.OWN_TOOLS and "mcp__r__close_popup" in real_agents.ALLOWED
