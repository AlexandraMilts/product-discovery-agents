"""Free tests of the API-key handling. The 'key' here is a made-up string. Nothing is billed anywhere."""
import pytest

from discovery_team import auth
from discovery_team.agents import PracticeAgents
from discovery_team.runner import Runner
from discovery_team.vault import MemoryBackend
from tests.helpers import cfg, drive, make, read, spent

FAKE = "sk-ant-" + "Zq9-" * 12


class KeyedPractice(PracticeAgents):
    needs_key = True


class WrongCredential(KeyedPractice):
    def run(self, spec):
        if spec.role == "customer_researcher":
            self.calls.append((spec.role, spec.step))
            raise auth.AuthProblem("A call was about to use 'none' instead of your API key, so it was stopped.")
        return super().run(spec)


@pytest.fixture
def store(monkeypatch):
    s = MemoryBackend()
    monkeypatch.setattr(auth, "backend", lambda: s)
    return s


def test_save_status_use_and_forget(store):
    assert not auth.is_saved()
    auth.save(f"  {FAKE}\n")  # stray spaces from pasting are trimmed
    assert auth.is_saved() and auth.sdk_env({"settings": {}}) == {"ANTHROPIC_API_KEY": FAKE}
    auth.forget()
    assert not auth.is_saved()


@pytest.mark.parametrize("bad", ["", "hello", "sk-ant-short", "sk-ant-" + "a b " * 20, "Bearer " + FAKE, FAKE + "\nsecond line", "sk-" + "x" * 50])
def test_something_that_is_not_a_key_is_refused_and_nothing_is_saved(store, bad):
    with pytest.raises(auth.AuthProblem) as e:
        auth.save(bad)
    assert not auth.is_saved()
    assert not bad.strip() or bad.strip() not in str(e.value)


def test_no_saved_key_means_no_call_and_the_message_says_how_to_fix_it(store):
    with pytest.raises(auth.AuthProblem, match="discovery key set"):
        auth.sdk_env({"settings": {"auth": "api_key"}})
    assert auth.sdk_env({"settings": {"auth": "account"}}) == {}


def test_a_call_that_did_not_use_our_key_is_stopped_and_the_message_never_contains_the_key(store):
    auth.save(FAKE)
    init = lambda src: type("M", (), {"subtype": "init", "data": {"apiKeySource": src}})()
    auth.check_first_message(init("ANTHROPIC_API_KEY"), {"settings": {}})  # fine
    for wrong in ("none", "oauth", "user", None):
        with pytest.raises(auth.AuthProblem) as e:
            auth.check_first_message(init(wrong), {"settings": {}})
        assert FAKE not in str(e.value)
    auth.check_first_message(type("M", (), {"subtype": "other", "data": {}})(), {"settings": {}})  # other messages are ignored


def test_the_shipped_settings_ask_for_the_api_key():
    from discovery_team import config
    assert config.load()["settings"]["auth"] == "api_key"


def test_a_real_run_without_a_key_stops_before_any_money_is_set_aside(tmp_path, store):
    root = make(tmp_path, config=cfg())
    status, _ = drive(root, KeyedPractice())
    assert status == "stopped_limit" and "discovery key set" in read(root, "state.json")["stop_reason"]
    assert spent(root) == 0 and read(root, "budget.json")["calls"] == []


def test_with_a_key_saved_the_run_goes_on_and_the_key_is_written_nowhere_in_the_project(tmp_path, store):
    auth.save(FAKE)
    root = make(tmp_path, config=cfg())
    status, _ = drive(root, KeyedPractice())
    assert status == "done"
    for path in root.rglob("*"):
        if path.is_file():
            assert FAKE.encode() not in path.read_bytes(), path


def test_a_call_with_the_wrong_credential_ends_the_whole_run_and_is_not_retried(tmp_path, store):
    auth.save(FAKE)
    agents = WrongCredential()
    root = make(tmp_path, config=cfg())
    status, _ = drive(root, agents)
    assert status == "stopped_limit" and "instead of your API key" in read(root, "state.json")["stop_reason"]
    assert len([c for c in agents.calls if c[0] == "customer_researcher"]) == 1  # tried once, never again


# ---- the AI's own list of tools ------------------------------------------------------------------------------------
def init_with(tools):
    data = {"apiKeySource": "ANTHROPIC_API_KEY"}
    if tools is not None:
        data["tools"] = tools
    return type("M", (), {"subtype": "init", "data": data})()


EXPECTED = ["mcp__r__open_page", "mcp__r__click", "mcp__r__save_fact", "WebSearch"]


def test_a_call_that_has_every_tool_it_needs_goes_on():
    auth.check_tools(init_with(EXPECTED + ["Other"]), EXPECTED)
    auth.check_tools(init_with([{"name": t} for t in EXPECTED]), EXPECTED)  # tools given as objects also work
    auth.check_tools(init_with([]), [])


@pytest.mark.parametrize("have", [["mcp__r__open_page", "mcp__r__click", "mcp__r__save_fact"],          # no web search
                                  ["WebSearch", "mcp__r__click", "mcp__r__save_fact"],                     # no browser tool
                                  [], None, "WebSearch"])                                                  # nothing, unreadable
def test_missing_web_search_or_browser_tools_stop_the_call_at_once(have):
    with pytest.raises(auth.ToolsMissing):
        auth.check_tools(init_with(have), EXPECTED)


def test_messages_that_are_not_the_first_one_are_ignored():
    auth.check_tools(type("M", (), {"subtype": "other", "data": {}})(), EXPECTED)


class NoSearch(KeyedPractice):
    def run(self, spec):
        raise auth.ToolsMissing("The AI is missing tools it needs: WebSearch. The run was stopped before it did any work.")


def test_a_call_without_its_tools_ends_the_run_and_costs_a_cent_not_the_whole_hold(tmp_path, store):
    auth.save(FAKE)
    root = make(tmp_path, config=cfg())
    status, _ = drive(root, NoSearch())
    state = read(root, "state.json")
    assert status == "stopped_limit" and "missing tools" in state["stop_reason"] and "WebSearch" in state["stop_reason"]
    assert spent(root) == pytest.approx(0.01)
