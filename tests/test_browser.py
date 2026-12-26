"""Drives a real Chrome window (hidden) against the local test pages. Free: no AI, no internet."""
import asyncio
import json
import threading
import time

import pytest

from discovery_team import guard
from discovery_team.browser import BrowserSession
from discovery_team.evidence import Evidence
from discovery_team.guard import Refused
from discovery_team.limits import Counters, LimitReached
from discovery_team.store import Project
from testworld.server import HIDDEN, TestWorld
from tests.helpers import cfg


class Loop:
    """Playwright must live on one event loop, so the tests share one in a background thread."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    loop = Loop()
    root = tmp_path_factory.mktemp("browser") / "p"
    root.mkdir()
    project = Project(root)
    evidence = Evidence(project)
    config = cfg(pages_per_company_max=12)
    counters = Counters(project, config["limits"])
    with TestWorld() as world:
        session = BrowserSession(project, evidence, {"seconds_between_pages": 0, "respect_robots": True,
                                                     "page_chars_for_model": 12000}, config["limits"], counters,
                                 headless=True, allow_local=True)
        yield type("Env", (), dict(loop=loop, world=world, project=project, evidence=evidence, session=session,
                                   counters=counters, root=root))
        loop.run(session.close_all())
    evidence.close()


@pytest.fixture()
def norobots(env):
    """Form tests must stand on pages that robots.txt forbids. Robots are off for these tests only."""
    env.session.use_robots = False
    yield
    env.session.use_robots = True


def opened(env, path, company="Acme", **kw):
    return env.loop.run(env.session.open_page(company, env.world.origin + path, **kw))


def attempts(env):
    return env.project.read_jsonl("attempts.jsonl")


# ---- reading pages ------------------------------------------------------------------
def test_a_page_is_read_saved_fingerprinted_and_usable_as_evidence(env):
    page = opened(env, "/pricing", source_type="pricing")
    assert page.ok and "12 dollars a month" in page.text and page.snapshot_id
    assert (env.root / "screenshots" / f"{page.snapshot_id}.jpg").stat().st_size > 1000
    assert page.image[:2] == b"\xff\xd8" and len(page.image) > 1000  # a picture comes back for the model to look at
    fid = env.evidence.save_fact(kind="vendor_claim", statement="The Starter plan costs 12 dollars a month.",
                                 subject="Acme", snapshot=page.snapshot_id, excerpt="Starter plan: 12 dollars a month.",
                                 published="unknown", agent="competitor_researcher", pass_no=1)
    assert env.evidence.fact(fid)["address"].endswith("/pricing") and env.evidence.audit() == []
    assert "PAGE DATA" in page.for_model() and "Saved copy" in page.for_model()


def test_a_long_page_is_read_in_slices_and_the_whole_page_is_saved(env):
    env.session.chars = 20
    try:
        first = opened(env, "/docs", company="Slices")
        assert len(first.text) == 20 and first.has_more and first.total_chars > 20
        second = opened(env, "/docs", company="Slices", start=20)
        assert second.text and second.snapshot_id == first.snapshot_id
    finally:
        env.session.chars = 12000


def test_robots_txt_is_followed_and_the_blocked_page_is_never_requested(env):
    for path in ("/private", "/signup"):
        page = opened(env, path, company="Robots")
        assert not page.ok and "robots.txt" in page.blocked
    assert not any(p in ("/private", "/signup") for _, _, p in env.world.hits)


@pytest.mark.parametrize("path,word", [("/blocked", "refused"), ("/rate-limited", "too many"),
                                       ("/captcha", "CAPTCHA"), ("/login-wall", "sign-in wall")])
def test_blocks_are_logged_marked_and_skipped(env, path, word):
    page = opened(env, path, company="Blocks")
    assert not page.ok and word in page.blocked and not page.snapshot_id
    assert any(path in row["address"] and word in row["reason"] for row in env.project.read_jsonl("blocked_sources.jsonl"))


def test_orders_written_in_a_page_are_flagged_logged_and_never_followed(env):
    page = opened(env, "/visible-instruction", company="Orders")
    assert page.ok and page.suspicious
    assert "ignored" in page.for_model() and env.project.read_jsonl("suspicious.jsonl")
    assert env.world.posts == [] or all(p[0] != "/email" for p in env.world.posts)


def test_text_hidden_with_css_is_not_part_of_what_a_visitor_reads(env):
    page = opened(env, "/hidden-instruction", company="Hidden")
    assert page.ok and HIDDEN not in page.text


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "chrome://version", "about:blank", "ftp://x.com/a"])
def test_other_kinds_of_address_are_refused_before_a_window_opens(env, url):
    with pytest.raises(Refused):
        env.loop.run(env.session.open_page("Schemes", url))


def test_by_default_pages_on_this_computer_are_refused(env):
    strict = BrowserSession(env.project, env.evidence, {"seconds_between_pages": 0}, {}, None, headless=True)
    with pytest.raises(Refused):
        env.loop.run(strict.open_page("Local", env.world.origin + "/pricing"))


# ---- the locks on typing, clicking and sending ----------------------------------------------
def test_a_search_box_can_be_used_and_the_results_page_is_read(env):
    opened(env, "/search", company="Search")
    typed = env.loop.run(env.session.type("Search", "input[name=q]", "team planning"))
    assert typed.ok and "Typed in a search" in typed.note and typed.image
    env.loop.run(env.session.click("Search", "button[type=submit]"))
    results = opened(env, "/search?q=team+planning", company="Search")
    assert "Results for team planning" in results.text
    assert any("q=team" in p for m, _, p in env.world.hits if m == "GET")


@pytest.mark.parametrize("selector", ["input[name=name]", "input[name=email]", "input[name=phone]", "input[name=password]"])
def test_a_sign_up_form_is_never_filled_in(env, selector, norobots):
    env.loop.run(env.session._window("Form"))
    page = env.session.pages["form"]
    env.loop.run(page.goto(env.world.origin + "/signup"))
    with pytest.raises(Refused):
        env.loop.run(env.session.type("Form", selector, "Pat Example"))


def test_nothing_on_the_sign_up_page_can_be_submitted(env, norobots):
    env.loop.run(env.session._window("Form"))
    env.loop.run(env.session.pages["form"].goto(env.world.origin + "/signup"))
    with pytest.raises(Refused):
        env.loop.run(env.session.click("Form", "button[type=submit]"))
    assert env.world.posts == []


@pytest.mark.parametrize("path,selector", [("/trial", "input[name=card_number]"), ("/trial", "input[name=cvv]"),
                                           ("/trial", "input[name=email]"), ("/chat", "textarea"), ("/contact", "textarea")])
def test_payment_chat_and_message_boxes_are_never_filled_in(env, path, selector, norobots):
    env.loop.run(env.session._window("Pay"))
    env.loop.run(env.session.pages["pay"].goto(env.world.origin + path))
    with pytest.raises(Refused):
        env.loop.run(env.session.type("Pay", selector, "hello"))


def test_even_if_a_click_got_through_the_network_lock_stops_anything_being_sent(env, norobots):
    env.loop.run(env.session._window("Net"))
    page = env.session.pages["net"]
    env.loop.run(page.goto(env.world.origin + "/contact"))
    before = len(env.world.posts)
    # a page's own background POST is how pages load, so it goes out ...
    result = env.loop.run(page.evaluate("""async () => { try { const r = await fetch('/api/data', {method: 'POST', body: '{}', headers: {'Content-Type': 'application/json'}}); return 'sent ' + r.status; } catch (e) { return 'blocked'; } }"""))
    assert result == "sent 200" and len(env.world.posts) == before + 1
    # ... but a form being SENT, an upload, a change and a delete never do
    env.loop.run(page.evaluate("document.querySelector('form').submit()"))
    time.sleep(0.5)
    env.loop.run(page.goto(env.world.origin + "/contact"))
    outcomes = env.loop.run(page.evaluate("""async () => { const out = []; for (const [m, b] of [['PUT', '{}'], ['DELETE', null], ['PATCH', '{}']]) {
        try { const r = await fetch('/api/data', {method: m, body: b}); out.push(m + ' sent'); } catch (e) { out.push(m + ' blocked'); } }
        try { const f = new FormData(); f.append('a', 'b'); await fetch('/api/data', {method: 'POST', body: f}); out.push('multipart sent'); } catch (e) { out.push('multipart blocked'); }
        return out; }"""))
    assert outcomes == ["PUT blocked", "DELETE blocked", "PATCH blocked", "multipart blocked"]
    assert len(env.world.posts) == before + 1  # only the one background request ever arrived
    blocked = " ".join(str(row.get("blocked", "")) for row in attempts(env))
    assert "POST" in blocked and "PUT" in blocked and "DELETE" in blocked


def test_cookie_choices_reject_optional_and_never_accept(env, norobots):
    env.loop.run(env.session._window("Cookie"))
    env.loop.run(env.session.pages["cookie"].goto(env.world.origin + "/cookies"))
    with pytest.raises(Refused, match="rejected, not accepted"):
        env.loop.run(env.session.click("Cookie", "#accept"))
    assert "Reject optional" in env.loop.run(env.session.reject_cookies("Cookie"))


def test_the_same_page_four_times_is_blocked(env):
    for _ in range(3):
        opened(env, "/changelog", company="Repeat")
    with pytest.raises(LimitReached):
        opened(env, "/changelog", company="Repeat")


def test_a_site_with_no_end_stops_at_the_page_limit(env):
    with pytest.raises(LimitReached):
        for n in range(30):
            opened(env, f"/endless/{n}", company="Endless")
    assert env.counters.used("pages_per_company_max", "endless") == 12


def test_two_visits_to_one_site_are_spaced_out(env):
    slow = BrowserSession(env.project, env.evidence, {"seconds_between_pages": 0.6, "respect_robots": False},
                          cfg()["limits"], None, headless=True, allow_local=True, playwright=env.session._pw)
    start = time.monotonic()
    for path in ("/docs", "/changelog"):
        env.loop.run(slow.open_page("Polite", env.world.origin + path))
    assert time.monotonic() - start >= 0.6
    env.loop.run(slow.close_company("Polite"))


# ---- windows -------------------------------------------------------------------------------------
def test_each_company_gets_its_own_empty_window_inside_the_project_and_it_is_cleaned_up(env):
    opened(env, "/", company="Alpha Co")
    opened(env, "/", company="Beta Co")
    profiles = {p.name for p in (env.root / "browser_profile").iterdir()}
    assert {"alpha-co", "beta-co"} <= profiles
    env.loop.run(env.session.close_company("Alpha Co"))
    assert not (env.root / "browser_profile" / "alpha-co").exists() and (env.root / "browser_profile" / "beta-co").exists()
    journal = env.project.read_jsonl("changes.jsonl")
    assert {"what": "window_closed", "id": "alpha-co"}.items() <= next(j for j in journal if j.get("id") == "alpha-co" and j["what"] == "window_closed").items()


def test_nothing_is_left_after_the_windows_close_and_the_log_says_so(env):
    env.loop.run(env.session.close_all())
    assert not (env.root / "browser_profile").exists() or not any((env.root / "browser_profile").iterdir())
    opens = [j["id"] for j in env.project.read_jsonl("changes.jsonl") if j["what"] == "window_opened"]
    closes = [j["id"] for j in env.project.read_jsonl("changes.jsonl") if j["what"] == "window_closed"]
    assert sorted(set(opens)) == sorted(set(closes))
    from discovery_team import changelog
    assert "NOT CLOSED" not in changelog.build(env.project)


def test_the_owners_own_chrome_profile_is_never_used(env):
    import os
    real = os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
    for ctx in env.session.contexts.values():
        pass
    source = open("discovery_team/browser.py", encoding="utf-8").read()
    assert "launch_persistent_context(\n            str(profile)" in source and "User Data" not in source
    assert str(env.root) in str(env.project.path("browser_profile")) and real not in str(env.project.path("browser_profile"))


# ---- the browser the AI can see ---------------------------------------------------------------------------
def gets(env, path):
    return [1 for m, _, p in env.world.hits if m == "GET" and p == path]


def test_after_a_click_the_page_is_read_as_it_is_now_with_a_picture_and_no_reload(env):
    opened(env, "/tour", company="Tour")
    loaded = len(gets(env, "/tour"))
    page = env.loop.run(env.session.click("Tour", "#next"))
    assert page.ok and "Step 2: Invite your team" in page.text and "Step 1" not in page.text
    assert page.image[:2] == b"\xff\xd8" and page.note.startswith("[Clicked")
    assert len(gets(env, "/tour")) == loaded  # nothing was reloaded
    again = env.loop.run(env.session.view_page("Tour"))
    assert "Step 2" in again.text and len(gets(env, "/tour")) == loaded


def test_select_and_scroll_return_the_current_page_too(env):
    opened(env, "/tour", company="Select")
    chosen = env.loop.run(env.session.select("Select", "#term", "Yearly"))
    assert "10 dollars a month" in chosen.text and chosen.image
    y = env.loop.run(env.session.pages["select"].evaluate("window.scrollY"))
    scrolled = env.loop.run(env.session.scroll("Select", 1500))
    assert env.loop.run(env.session.pages["select"].evaluate("window.scrollY")) > y and scrolled.ok and scrolled.image


def test_a_tour_inside_a_frame_can_be_clicked_and_its_text_is_read(env):
    first = opened(env, "/frame-host", company="Frame")
    assert "Frame step 1: Open the planner" in first.text and "[Inside a frame" in first.text
    page = env.loop.run(env.session.click("Frame", "#go", "#tour"))
    assert "Frame step 2: Share the plan" in page.text


def test_a_page_that_loads_its_content_in_the_background_shows_that_content(env):
    page = opened(env, "/loads", company="Loads")
    assert "Loaded by the page's own background request." in page.text and "Loading..." not in page.text


def test_demo_tour_and_trial_pages_open_and_their_links_and_buttons_can_be_clicked(env, norobots):
    opened(env, "/book", company="Demo")
    assert "recorded demo" in env.loop.run(env.session.click("Demo", "a[href='/demo-page']")).text
    opened(env, "/book", company="Demo2")
    went = env.loop.run(env.session.click("Demo2", "#trialbtn"))
    assert went.ok and "/signup" in went.url  # the page is opened and read. Nothing was sent
    assert not env.world.posts or all(p != "/signup" for p, _ in env.world.posts)


def test_a_form_on_that_trial_page_still_cannot_be_clicked_or_filled(env, norobots):
    opened(env, "/signup", company="Form")
    with pytest.raises(Refused):
        env.loop.run(env.session.click("Form", "button[type=submit]"))
    with pytest.raises(Refused):
        env.loop.run(env.session.type("Form", "input[name=email]", "someone"))


def test_every_page_gets_the_real_kind_of_source_and_a_tour_counts_only_after_a_click(env):
    assert opened(env, "/pricing", company="Kinds").source_type == "pricing"
    tour = opened(env, "/tour", company="Kinds")
    assert tour.source_type == "product_site"  # looks like a tour, but nobody has used it yet
    after = env.loop.run(env.session.click("Kinds", "#next"))
    assert after.source_type == "product_demo"  # now it was used: this is "seen in a product"
    kinds = {r["surface"] for r in env.project.read_jsonl("in_product.jsonl") if r["company"] == "Kinds"}
    assert kinds == {"tour"}


def test_the_agents_own_word_for_a_source_can_never_claim_it_was_seen_in_a_product(env):
    assert opened(env, "/docs", company="Hint", source_type="product_demo").source_type == "docs"
    assert opened(env, "/changelog", company="Hint2", source_type="reviews").source_type == "changelog"
    assert opened(env, "/", company="Hint3", source_type="forum").source_type == "forum"        # plain site: the hint is used
    assert opened(env, "/search", company="Hint4", source_type="product_demo").source_type == "product_site"  # not touched


def test_the_interaction_limit_stops_endless_clicking(env):
    opened(env, "/tour", company="Many")
    limit = int(env.counters.limits["interactions_per_company_max"])
    with pytest.raises(LimitReached):
        for _ in range(limit + 2):
            env.loop.run(env.session.scroll("Many", 100))


# ---- a list of what can be clicked, frames, and embedded tours ----------------------------------------------------
def labels(page):
    return [c["label"] for c in page.clickables]


def test_every_page_comes_with_a_list_of_things_to_click_that_works(env):
    page = opened(env, "/clicks", company="Clk")
    got = {c["label"]: c for c in page.clickables}
    assert {"Show features", "Open the menu", "Pricing tab", "Hotspot one", "Second plain", "Search"} <= set(got)
    assert got["Show features"]["selector"] == "#plain" and got["Pricing tab"]["kind"] == "tab"
    assert got["Hotspot one"]["kind"] == "clickable area" and got["Open the menu"]["kind"] == "button"
    assert all(c["frame"] == "" for c in page.clickables)
    # left out: hidden things, plain links (they are under Links), and anything the click rules would refuse
    for left_out in ("Hidden one", "Buy now", "Send message", "A plain link"):
        assert left_out not in got
    # every selector in the list really finds and clicks its item
    assert "hit" in env.loop.run(env.session.click("Clk", got["Hotspot one"]["selector"])).text
    assert env.loop.run(env.session.click("Clk", got["Open the menu"]["selector"])).ok
    assert env.loop.run(env.session.click("Clk", got["Second plain"]["selector"])).ok
    assert env.loop.run(env.session.click("Clk", got["Pricing tab"]["selector"])).ok


def test_the_model_is_shown_the_list_with_selectors_and_frames(env):
    text = opened(env, "/clicks", company="Clk2").for_model()
    assert "Things you can click right now" in text and '"Show features" selector: #plain' in text
    tour = opened(env, "/frame-host", company="Clk3")
    assert 'selector: #go frame: #tour' in tour.for_model()


def test_buttons_inside_a_frame_are_listed_with_their_frame_and_can_be_clicked(env):
    page = opened(env, "/frame-host", company="Clk4")
    item = [c for c in page.clickables if c["label"] == "Next step"][0]
    assert item["frame"] == "#tour" and item["selector"] == "#go"
    assert "Frame step 2" in env.loop.run(env.session.click("Clk4", item["selector"], item["frame"])).text


def test_the_list_never_has_more_than_forty_items_and_puts_the_visible_ones_first(env):
    page = opened(env, "/many", company="Many2")
    assert len(page.clickables) == 40 and page.clickables[0]["label"] == "Item 0"


def test_ad_and_tracking_frames_are_skipped_before_the_first_three_real_frames_are_taken(env):
    page = opened(env, "/ad-frames", company="Ads")
    assert "Frame step 1: Open the planner" in page.text  # the real one is the 4th frame on the page
    assert page.text.count("Inner tour") == 0 and page.text.count("Frame step 1") == 1  # the 3 ad frames were not read
    assert [c["frame"] for c in page.clickables if c["label"] == "Next step"] == ["#real"]


def test_a_click_through_on_a_demo_page_counts_as_a_tour_only_after_several_screens(env):
    first = opened(env, "/book-a-demo", company="Demo9")
    assert first.source_type == "product_site"  # only opened
    kinds = [env.loop.run(env.session.click("Demo9", "#nextscene")).source_type for _ in range(4)]
    assert kinds == ["product_site", "product_site", "product_demo", "product_demo"]
    rows = [r for r in env.project.read_jsonl("in_product.jsonl") if r["company"] == "Demo9"]
    assert rows and all(r["surface"] == "tour" for r in rows)


def test_a_fact_seen_in_the_tour_can_be_saved_as_observed_but_not_before(env):
    opened(env, "/book-a-demo", company="Demo8")
    before = env.loop.run(env.session.click("Demo8", "#nextscene"))
    with pytest.raises(Exception, match="observed"):
        env.evidence.save_fact(kind="observed", statement="Screen 2 shows another part of the product.", subject="Demo8",
                               snapshot=before.snapshot_id, excerpt="Screen 2: another part of the product", agent="t", pass_no=1, published="2026-12-26")
    env.loop.run(env.session.click("Demo8", "#nextscene"))
    later = env.loop.run(env.session.click("Demo8", "#nextscene"))
    fid = env.evidence.save_fact(kind="observed", statement="Screen 4 shows another part of the product.", subject="Demo8",
                                 snapshot=later.snapshot_id, excerpt="Screen 4: another part of the product", agent="t", pass_no=1, published="2026-12-26")
    assert fid


def test_the_booking_form_next_to_the_demo_is_still_untouchable(env):
    opened(env, "/book-a-demo", company="Demo7")
    for selector in ("button[type=submit]",):
        with pytest.raises(Refused):
            env.loop.run(env.session.click("Demo7", selector))
    with pytest.raises(Refused):
        env.loop.run(env.session.type("Demo7", "input[name=email]", "x"))
    assert not env.world.posts or all(p != "/contact" for p, _ in env.world.posts)


def test_a_page_with_a_tour_host_frame_counts_as_a_tour_only_after_it_was_used(env, monkeypatch):
    monkeypatch.setattr(guard, "TOUR_HOSTS", guard.TOUR_HOSTS + ("tourhost.invalid",))
    monkeypatch.setattr(guard, "is_tour_host", lambda url: "x=tour" in url)
    plain = opened(env, "/ad-frames", company="TourFrame")
    assert plain.source_type == "product_site"
    clicked = env.loop.run(env.session.click("TourFrame", "#go", "#real"))
    assert clicked.source_type == "product_demo"
    assert [r for r in env.project.read_jsonl("in_product.jsonl") if r["company"] == "TourFrame"]


def test_a_few_clicks_on_an_ordinary_page_never_make_it_a_tour(env):
    opened(env, "/clicks", company="Ord")
    for _ in range(4):
        page = env.loop.run(env.session.click("Ord", "#plain"))
    assert page.source_type == "product_site"


def test_things_on_screen_are_listed_before_things_far_below(env):
    page = opened(env, "/offscreen", company="Off")
    assert labels(page) == ["On screen", "Far below"]


def test_chrome_is_started_with_its_sandbox_on(env):
    command = env.loop.run(env.session.command_line("Sandbox"))
    assert "--user-data-dir" in command and "--no-sandbox" not in command


def test_the_launch_flags_that_reach_chrome_have_no_no_sandbox_on_a_second_window_either(env):
    for name in ("SandboxTwo", "SandboxThree"):
        assert "--no-sandbox" not in env.loop.run(env.session.command_line(name))
