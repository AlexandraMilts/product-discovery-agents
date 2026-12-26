"""The free browser check, and the lock that needs it before any paid discovery run. No AI call. One test opens a visible Chrome window."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from discovery_team import precheck
from discovery_team.agents import PracticeAgents
from discovery_team.runner import Runner
from discovery_team.precheck import stale_reason
from testworld.server import TestWorld
from tests.helpers import cfg, drive, make, read, spent


def write(base, **over):
    data = {"passed": True, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "headless": False}
    data.update(over)
    (base / "checks").mkdir(exist_ok=True)
    (base / "checks" / "browser_check.json").write_text(json.dumps(data), encoding="utf-8")


def test_no_check_on_file_means_not_allowed(tmp_path):
    assert "has not been run" in stale_reason(tmp_path, 60)


@pytest.mark.parametrize("over,why", [
    (dict(passed=False), "did not pass"), (dict(headless=True), "visible window"), (dict(headless=None), "visible window"),
    (dict(at=(datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()), "the limit is 60"),
    (dict(at=(datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()), "minutes ago"),  # a clock in the future
    (dict(at="yesterday-ish"), "unreadable"),
])
def test_a_failed_headless_old_or_odd_check_is_not_good_enough(tmp_path, over, why):
    write(tmp_path, **over)
    assert why in stale_reason(tmp_path, 60)


def test_a_fresh_visible_passed_check_is_good_enough(tmp_path):
    write(tmp_path)
    assert stale_reason(tmp_path, 60) is None
    write(tmp_path, at=(datetime.now(timezone.utc) - timedelta(minutes=59)).isoformat())
    assert stale_reason(tmp_path, 60) is None


def test_a_broken_file_is_not_good_enough(tmp_path):
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / "browser_check.json").write_text("{not json", encoding="utf-8")
    assert "unreadable" in stale_reason(tmp_path, 60)


# ---- the lock in the runner ---------------------------------------------------------------------------------------
class NeedsBrowser(PracticeAgents):
    needs_browser = True


def test_without_a_good_check_no_call_starts_and_no_money_is_set_aside(tmp_path):
    root = make(tmp_path, config=cfg())
    status, _ = drive(root, NeedsBrowser())
    assert status == "stopped_limit" and "discovery check-browser" in read(root, "state.json")["stop_reason"]
    assert read(root, "budget.json")["calls"] == [] and spent(root) == 0


def test_with_a_headless_or_stale_check_it_is_also_refused(tmp_path):
    root = make(tmp_path, config=cfg())
    write(tmp_path, headless=True)
    assert drive(root, NeedsBrowser())[0] == "stopped_limit" and spent(root) == 0
    (tmp_path / "second").mkdir()
    root2 = make(tmp_path / "second", config=cfg())
    write(tmp_path / "second", at=(datetime.now(timezone.utc) - timedelta(hours=5)).isoformat())
    assert drive(root2, NeedsBrowser())[0] == "stopped_limit" and spent(root2) == 0


def test_with_a_good_check_the_run_goes_on(tmp_path):
    root = make(tmp_path, config=cfg())
    write(tmp_path)
    assert drive(root, NeedsBrowser())[0] == "done"


def test_practice_agents_need_no_check(tmp_path):
    assert drive(make(tmp_path, config=cfg()), PracticeAgents())[0] == "done"


# ---- the check itself, against the local test site, in a real visible window ---------------------------------------
def test_the_check_opens_a_visible_window_clicks_scrolls_rereads_and_gets_a_picture(tmp_path):
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#next", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] and result["headless"] is False and result["screenshot_bytes"] > 3000
    assert [s["step"] for s in result["steps"]] == [
        "open a real page", "the window is visible (not headless)", "Chrome's sandbox is on (it was NOT started with --no-sandbox)",
        "click a link", "scroll",
        "read the current page again without reloading", "a picture of the window comes back"]
    assert result["end_url"].endswith("/check-next")
    assert stale_reason(tmp_path, 60) is None
    assert not [p for p in (tmp_path / "checks").iterdir() if p.is_dir()]  # the throwaway window folder is gone


def test_a_check_that_cannot_click_fails_and_unlocks_nothing(tmp_path):
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#nope", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] is False and "No element matches" in result["error"]
    assert stale_reason(tmp_path, 60) is not None


# ---- real runs open a visible window ---------------------------------------------------------------------------
def test_a_real_run_opens_a_visible_window_unless_the_setting_is_turned_off(tmp_path, monkeypatch):
    from discovery_team import cli, config as config_mod, real_agents
    root = make(tmp_path, config=cfg())
    conf = json.loads((root / "config.json").read_text(encoding="utf-8"))
    conf["settings"]["agents"] = "real"
    (root / "config.json").write_text(json.dumps(conf), encoding="utf-8")
    seen = []

    class Fake(PracticeAgents):
        def __init__(self, headless=True, **kw):
            super().__init__()
            seen.append(headless)
    monkeypatch.setattr(real_agents, "RealResearchers", Fake)
    from discovery_team import workspace
    monkeypatch.setenv(workspace.ENV, str(tmp_path))
    cli._runner(root.name)
    assert seen == [False]  # the shipped settings: a visible window
    shipped = config_mod.load()
    shipped["settings"]["visible_browser"] = False
    monkeypatch.setattr(config_mod, "load", lambda: shipped)   # the MAIN file now says hidden...
    cli._runner(root.name)
    assert seen == [False, False]  # ...but the project keeps its own saved setting
    conf["settings"]["visible_browser"] = False                # the project's own setting says hidden
    (root / "config.json").write_text(json.dumps(conf), encoding="utf-8")
    cli._runner(root.name)
    assert seen == [False, False, True]


def test_what_was_seen_in_the_product_itself_is_worked_out_from_the_saved_pages(tmp_path):
    root = make(tmp_path, config=cfg())
    runner = Runner(root, PracticeAgents())
    runner.project.append_jsonl("in_product.jsonl", {"company": "Acme Co", "surface": "tour", "address": "https://a.invalid/tour"})
    runner.project.append_jsonl("in_product.jsonl", {"company": "Other", "surface": "trial", "address": "https://o.invalid/app"})
    runner._record_in_product("Acme Co", "A tour was open and I clicked through it.")
    runner._record_in_product("Beta Ltd", "")
    runner._record_in_product("Other", "Approved trial.")
    table = read(root, "work/in_product.json")
    assert table["Acme Co"] == {"seen": "tour", "why": "A tour was open and I clicked through it."}
    assert table["Beta Ltd"] == {"seen": "neither", "why": "the researcher gave no reason"}
    assert table["Other"]["seen"] == "trial"
    runner._record_in_product("Beta Ltd", "Only pages and a request form: no tour or trial on the site.")
    assert read(root, "work/in_product.json")["Beta Ltd"]["why"].startswith("Only pages")
    assert runner._material("competitors")["seen_in_the_product_itself"]["Acme Co"]["seen"] == "tour"


def test_a_check_with_no_picture_fails(tmp_path, monkeypatch):
    from discovery_team.browser import BrowserSession
    original = BrowserSession._capture

    async def no_picture(self, *a, **k):
        result = await original(self, *a, **k)
        result.image = b""
        return result
    monkeypatch.setattr(BrowserSession, "_capture", no_picture)
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#next", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] is False and "picture" in result["error"] and stale_reason(tmp_path, 60) is not None


def test_a_check_in_a_headless_window_fails(tmp_path, monkeypatch):
    from discovery_team.browser import BrowserSession
    original = BrowserSession.__init__

    def forced_headless(self, *a, **k):
        k["headless"] = True
        original(self, *a, **k)
    monkeypatch.setattr(BrowserSession, "__init__", forced_headless)
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#next", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] is False and "visible" in result["error"] and result["headless"] is True
    assert stale_reason(tmp_path, 60) is not None


# ---- Chrome's own protection must stay on ----------------------------------------------------------------------------
def test_a_check_fails_if_chrome_was_started_with_no_sandbox(tmp_path, monkeypatch):
    from discovery_team.browser import BrowserSession

    async def started_without_the_sandbox(self, company):
        return r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir=C:\x --no-sandbox --disable-extensions'
    monkeypatch.setattr(BrowserSession, "command_line", started_without_the_sandbox)
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#next", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] is False and "sandbox" in result["error"] and stale_reason(tmp_path, 60) is not None


def test_a_check_fails_if_chromes_command_line_cannot_be_read(tmp_path, monkeypatch):
    from discovery_team.browser import BrowserSession

    async def unreadable(self, company):
        return ""
    monkeypatch.setattr(BrowserSession, "command_line", unreadable)
    with TestWorld() as world:
        result = precheck.run_check(tmp_path, url=world.origin + "/check-start", click_selector="#next", pause=0,
                                    allow_local=True, say=lambda *_: None)
    assert result["passed"] is False and "could not be read" in result["error"]


def test_every_place_that_starts_chrome_turns_the_sandbox_on_and_none_turns_it_off():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    seen = 0
    for path in list((root / "discovery_team").rglob("*.py")) + list((root / "tests").rglob("*.py")) + list((root / "scripts").rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if "tests" not in path.parts and path.name != "precheck.py":  # the tests and the check itself have to name the flag to look for it
            assert "--no-sandbox" not in text and "chromium_sandbox=False" not in text and "ignore_default_args" not in text, path.name
        for call in re.finditer(r"\.(launch_persistent_context|launch)\(", text):
            if "chromium." not in text[max(0, call.start() - 20):call.start() + 20]:
                continue
            seen += 1
            assert "chromium_sandbox=True" in text[call.start():call.start() + 600], f"{path.name}: Chrome started without chromium_sandbox=True"
    assert seen >= 2  # browser.py and trial.py
