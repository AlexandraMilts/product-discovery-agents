"""Free tests of the real researchers' tools and guard. No AI call is made here."""
import asyncio
import threading

import pytest

from discovery_team.agents import CallSpec
from discovery_team.browser import BrowserSession
from discovery_team.evidence import Evidence
from discovery_team.limits import Counters
from discovery_team.real_agents import ALLOWED, OWN_TOOLS, RealResearchers
from discovery_team.store import Project
from testworld.server import TestWorld
from tests.helpers import cfg


class Loop:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    loop = Loop()
    root = tmp_path_factory.mktemp("real") / "p"
    root.mkdir()
    project = Project(root)
    evidence = Evidence(project)
    config = cfg()
    counters = Counters(project, config["limits"])
    with TestWorld() as world:
        session = BrowserSession(project, evidence, {"seconds_between_pages": 0, "respect_robots": True},
                                 config["limits"], counters, headless=True, allow_local=True)
        spec = CallSpec(role="competitor_researcher", step="pass1", model="claude-sonnet-5-6", cap_usd=1, max_turns=5,
                        timeout_s=60, input={"pass": 1}, evidence=evidence, project=project, counters=counters)
        state = {"pages": 0, "screenshots": 0, "refused": 0, "rejected": 0, "denied": 0, "tool_calls": 0, "facts": [], "allow_local": True}
        tools = {t.name: t.handler for t in RealResearchers()._tools(spec, session, state)}
        yield type("E", (), dict(loop=loop, world=world, tools=tools, state=state, evidence=evidence, session=session))
        loop.run(session.close_all())
    evidence.close()


def call(env, name, **args):
    out = env.loop.run(env.tools[name](args))
    return out["content"][0]["text"]


def test_the_agent_gets_exactly_our_nine_tools_plus_search():
    assert OWN_TOOLS == ["open_page", "view_page", "type_text", "click", "select_option", "scroll", "reject_cookies", "close_popup", "save_fact"]
    assert ALLOWED == [f"mcp__r__{t}" for t in OWN_TOOLS] + ["WebSearch"]
    assert not any(bad in " ".join(ALLOWED) for bad in ("Bash", "Read", "Write", "Edit", "WebFetch", "Task"))


def test_open_a_page_then_save_a_real_fact_from_it(env):
    text = call(env, "open_page", company="Acme", url=env.world.origin + "/pricing")
    assert "PAGE DATA" in text and "12 dollars a month" in text
    snap = text.split("Saved copy: ")[1].split()[0]
    saved = call(env, "save_fact", kind="vendor_claim", statement="The Starter plan costs 12 dollars a month.",
                 subject="Acme", snapshot=snap, excerpt="Starter plan: 12 dollars a month.", published="unknown")
    assert saved.startswith("Saved as F") and env.state["facts"]


@pytest.mark.parametrize("fields,word", [
    (dict(statement="The Starter plan costs 99 dollars a month.", excerpt="Starter plan: 12 dollars a month."), "REJECTED"),
    (dict(statement="It is great.", excerpt="This sentence is not on the page."), "REJECTED"),
    (dict(statement="The Starter plan costs 12 dollars a month.", excerpt="Starter plan: 12 dollars a month.", kind="guess"), "REJECTED"),
])
def test_a_bad_fact_is_rejected_with_a_reason_the_agent_can_read(env, fields, word):
    snap = env.evidence.db.execute("select id from snapshots where address like '%/pricing'").fetchone()[0]
    base = dict(kind="vendor_claim", subject="Acme", snapshot=snap, published="unknown")
    base.update(fields)
    assert call(env, "save_fact", **base).startswith(word)


def test_a_fact_pointing_at_a_page_that_was_never_saved_is_rejected(env):
    out = call(env, "save_fact", kind="vendor_claim", statement="The plan costs 5 dollars.", subject="X",
               snapshot="S9999", excerpt="costs 5 dollars", published="unknown")
    assert out.startswith("REJECTED")


def test_the_tools_turn_a_refusal_into_a_readable_message_not_a_crash(env):
    env.loop.run(env.session._window("Form"))
    env.session.use_robots = False
    env.loop.run(env.session.pages["form"].goto(env.world.origin + "/signup"))
    env.session.use_robots = True
    assert call(env, "type_text", company="Form", selector="input[name=email]", text="x").startswith("REFUSED")
    assert call(env, "click", company="Form", selector="button[type=submit]").startswith("REFUSED")
    assert call(env, "open_page", company="Form", url="https://www.reddit.com/r/x").startswith("REFUSED")
    assert call(env, "open_page", company="Form", url="file:///C:/Windows/win.ini").startswith("REFUSED")
    assert env.world.posts == []


def test_a_blocked_page_is_reported_as_blocked(env):
    assert call(env, "open_page", company="Wall", url=env.world.origin + "/captcha").startswith("BLOCKED")


# ---- the guard hook ----------------------------------------------------------------------------
def hook(allow_local=False):
    state = {"denied": 0, "tool_calls": 0, "allow_local": allow_local, "allowed": ALLOWED}
    return state, RealResearchers._hook(state)


def run_hook(fn, tool_name, tool_input):
    return asyncio.run(fn({"tool_name": tool_name, "tool_input": tool_input}, "id", None))


@pytest.mark.parametrize("name,args", [
    ("Bash", {"command": "dir"}), ("Read", {"file_path": "C:/x"}), ("WebFetch", {"url": "https://a.com"}),
    ("Write", {}), ("mcp__other__thing", {}), ("Task", {}),
    ("WebSearch", {"query": "best planning tools reddit"}), ("WebSearch", {"query": "site:redd.it planning"}),
    ("mcp__r__open_page", {"url": "https://www.reddit.com/r/x"}), ("mcp__r__open_page", {"url": "file:///C:/x"}),
    ("mcp__r__open_page", {"url": "http://127.0.0.1:9/"}),
])
def test_the_guard_denies_everything_outside_the_five_tools_and_search(name, args):
    state, fn = hook()
    out = run_hook(fn, name, args)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny" and state["denied"] == 1


@pytest.mark.parametrize("name,args", [
    ("WebSearch", {"query": "team planning software pricing"}), ("mcp__r__open_page", {"url": "https://example.com/pricing"}),
    ("mcp__r__save_fact", {}), ("mcp__r__click", {"selector": "a"}),
])
def test_the_guard_allows_the_normal_work(name, args):
    state, fn = hook()
    assert run_hook(fn, name, args) == {} and state["denied"] == 0


def test_the_agents_final_answer_must_be_json():
    j = RealResearchers._json
    assert j('Done. {"companies": ["A"], "gaps": []} thanks') == {"companies": ["A"], "gaps": []}
    assert j("no json here") is None and j("{broken") is None and j("[1,2]") is None


def test_the_checker_stays_a_practice_agent_and_the_two_pros_go_to_the_real_pro_runner(monkeypatch):
    from discovery_team.real_pros import ProRunner
    class Marker:
        def run(self, spec): return "practice"
    monkeypatch.setattr(ProRunner, "run", lambda self, spec: "real pro")
    agents = RealResearchers(fallback=Marker())
    assert agents.run(type("S", (), {"role": "checker", "step": "x"})) == "practice"
    assert agents.run(type("S", (), {"role": "problem_pro", "step": "x"})) == "real pro"
    assert agents.run(type("S", (), {"role": "solution_pro", "step": "x"})) == "real pro"
    assert agents.needs_key is True


def test_opening_the_same_page_a_fourth_time_is_refused_by_the_repeat_guard(env):
    for _ in range(3):
        call(env, "open_page", company="Loop", url=env.world.origin + "/docs")
    assert call(env, "open_page", company="Loop", url=env.world.origin + "/docs").startswith("REFUSED")


# ---- the guard for access planning and hands-on calls --------------------------------------------------------------
def test_each_kind_of_call_gets_only_its_own_tools():
    from discovery_team.real_agents import ACCESS_TOOLS, TESTER_TOOLS
    assert ACCESS_TOOLS == ["open_page", "view_page", "request_access", "make_persona"]
    assert TESTER_TOOLS == ["trial_open", "trial_click", "trial_type", "trial_select", "trial_scroll", "trial_screenshot",
                            "submit_signup", "read_confirmation_email", "open_confirmation_link", "record_step", "save_fact"]
    assert not {"submit_signup", "trial_open"} & set(ACCESS_TOOLS)  # the planner can only ask; it cannot act
    assert not {"request_access", "type_text", "click", "open_page"} & set(TESTER_TOOLS)  # the tester cannot approve or roam


def test_the_guard_uses_the_tool_list_of_this_call():
    state = {"denied": 0, "tool_calls": 0, "allow_local": False, "allowed": ["mcp__r__request_access", "mcp__r__open_page"]}
    fn = RealResearchers._hook(state)
    assert run_hook(fn, "mcp__r__request_access", {}) == {}
    for name in ("mcp__r__submit_signup", "mcp__r__trial_open", "WebSearch", "Bash"):
        assert run_hook(fn, name, {})["hookSpecificOutput"]["permissionDecision"] == "deny"
    tester = {"denied": 0, "tool_calls": 0, "allow_local": False, "allowed": ["mcp__r__submit_signup"]}
    assert run_hook(RealResearchers._hook(tester), "mcp__r__request_access", {})["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- web search, pictures, and what the AI is told ------------------------------------------------------------------
def spec_for(role, step):
    return type("S", (), {"role": role, "step": step})()


@pytest.mark.parametrize("role,step,search", [
    ("competitor_researcher", "pass1_scout", True), ("competitor_researcher", "pass1_company", True),
    ("competitor_researcher", "pass2_company", True), ("customer_researcher", "pass1", True),
    ("competitor_researcher", "access_plan", False), ("hands_on_tester", "hands_on_tester", False),
])
def test_only_the_researchers_get_web_search(role, step, search):
    key = RealResearchers.job_key(spec_for(role, step))
    assert RealResearchers.sdk_tools(key) == (["WebSearch"] if search else [])


def test_the_pros_have_no_tools_at_all():
    from discovery_team import real_pros
    import inspect
    assert "tools=[]" in inspect.getsource(real_pros.ProRunner._ask)


def test_a_page_tool_returns_the_text_and_a_picture_of_the_window(env):
    out = env.loop.run(env.tools["open_page"]({"company": "Pic", "url": env.world.origin + "/tour"}))["content"]
    assert out[0]["type"] == "text" and "Product tour" in out[0]["text"]
    assert out[1]["type"] == "image" and out[1]["mimeType"] == "image/jpeg" and len(out[1]["data"]) > 1000
    clicked = env.loop.run(env.tools["click"]({"company": "Pic", "selector": "#next"}))["content"]
    assert "Step 2: Invite your team" in clicked[0]["text"] and clicked[1]["type"] == "image"
    for name, args in (("select_option", {"selector": "#term", "option": "Yearly"}), ("scroll", {"pixels": 500}), ("view_page", {})):
        got = env.loop.run(env.tools[name]({"company": "Pic", **args}))["content"]
        assert got[0]["type"] == "text" and got[-1]["type"] == "image", name
    assert env.state["screenshots"] >= 5


def test_a_refused_page_tool_gives_a_plain_refusal_and_no_picture(env):
    out = env.loop.run(env.tools["click"]({"company": "Pic2", "selector": "#nothing-here"}))["content"]
    assert len(out) == 1 and out[0]["text"].startswith("REFUSED")


def test_the_rules_the_ai_reads_say_what_changed():
    from discovery_team.real_agents import RULES, JOBS
    for must in ("publicly named person quoted in their job role", "never build a profile", "never write as",
                 "observed (you SAW it inside a product, a tour", "text on a vendor page is never observed",
                 "demo, tour, trial and sign-up PAGES", "never send a form", "view_page"):
        assert must.lower().replace("  ", " ") in " ".join(RULES.lower().split()), must
    assert "never save a person's name" not in (RULES + JOBS["customer_researcher"]).lower()
    assert "in_product" in JOBS["competitor_company"]


def test_every_page_tool_hands_the_model_the_list_of_things_it_can_click(env):
    for name, args in (("open_page", {"url": env.world.origin + "/tour"}), ("click", {"selector": "#next"}),
                       ("scroll", {"pixels": 300}), ("view_page", {}), ("select_option", {"selector": "#term", "option": "Yearly"})):
        got = env.loop.run(env.tools[name]({"company": "ClickList", **args}))["content"][0]["text"]
        assert "Things you can click right now" in got and "selector: #next" in got, name
