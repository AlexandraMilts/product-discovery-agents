"""Each project keeps its own saved limits and settings. Real calls read those, never the main config.toml."""
import json

import pytest

from discovery_team import cli, config as config_mod, real_agents, real_pros, workspace
from discovery_team.agents import CallSpec
from discovery_team.evidence import Evidence
from discovery_team.real_agents import RealResearchers
from discovery_team.store import Project


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv(workspace.ENV, str(tmp_path / "ws"))
    workspace.set_folder(str(tmp_path / "ws"), local_file=tmp_path / "local.toml")
    return tmp_path / "ws"


def saved(ws, name):
    return json.loads((ws / "projects" / name / "config.json").read_text(encoding="utf-8"))


def test_new_with_companies_saves_that_number_in_the_project(ws, capsys):
    assert cli.main(["new", "p1", "A question?", "--companies", "3"]) == 0
    assert saved(ws, "p1")["limits"]["companies_max"] == 3 and "Companies to study: 3" in capsys.readouterr().out
    assert cli.main(["new", "p2", "A question?"]) == 0     # without it: the starting value from config.toml
    assert saved(ws, "p2")["limits"]["companies_max"] == config_mod.load()["limits"]["companies_max"]


@pytest.mark.parametrize("bad", ["0", "11", "-2"])
def test_a_silly_number_of_companies_is_refused_and_nothing_is_created(ws, bad):
    with pytest.raises(SystemExit, match="from 1 to 10"):
        cli.main(["new", "bad", "A question?", "--companies", bad])
    assert not (ws / "projects" / "bad").exists()


def test_the_other_limits_of_a_project_are_untouched_by_the_companies_number():
    base = config_mod.load()
    changed = config_mod.with_companies(base, 4)
    assert changed["limits"]["companies_max"] == 4 and base["limits"]["companies_max"] != 4
    assert {k: v for k, v in changed["limits"].items() if k != "companies_max"} == {k: v for k, v in base["limits"].items() if k != "companies_max"}


def test_a_project_reads_its_own_saved_config_not_the_main_file(ws):
    cli.main(["new", "own", "A question?", "--companies", "2"])
    project = Project(ws / "projects" / "own")
    mine = config_mod.for_project(project)
    assert mine["limits"]["companies_max"] == 2 and mine == saved(ws, "own")
    assert config_mod.for_project(None) == config_mod.load()                 # no project: the main file
    assert config_mod.for_project(Project(ws / "nothing-here")) == config_mod.load()   # an old project without a saved copy


def test_the_researchers_job_text_uses_the_projects_number_of_companies(ws, monkeypatch):
    """The real call is run with a stand-in for the AI service. It must read companies_max and the searches from the project."""
    from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
    from discovery_team import auth
    cli.main(["new", "mine", "A question?", "--companies", "2"])
    root = ws / "projects" / "mine"
    mine = saved(ws, "mine")
    mine["limits"]["search_rounds_per_pass"] = 7
    (root / "config.json").write_text(json.dumps(mine), encoding="utf-8")    # only this project is different
    seen = {}

    async def fake_query(prompt, options):
        seen["prompt"] = options.system_prompt
        yield AssistantMessage(content=[TextBlock(text='{"companies": ["A"], "gaps": []}')], model="m")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s",
                            total_cost_usd=0.0, stop_reason="end_turn")
    seen_cfg = []
    monkeypatch.setattr(real_agents, "query", fake_query)
    monkeypatch.setattr(auth, "sdk_env", lambda cfg: seen_cfg.append(cfg) or {})
    monkeypatch.setattr(auth, "check_first_message", lambda m, cfg: seen_cfg.append(cfg))
    monkeypatch.setattr(auth, "check_tools", lambda *a, **k: None)
    project = Project(root)
    spec = CallSpec(role="competitor_researcher", step="pass1", model="m", cap_usd=1, max_turns=3, timeout_s=30,
                    input={"pass": 1}, evidence=Evidence(project), project=project)
    RealResearchers(headless=True).run(spec)
    assert "at most 2 companies, with at most 7 web searches" in seen["prompt"]
    assert seen_cfg and all(c["limits"]["companies_max"] == 2 for c in seen_cfg)   # the key check read this project's settings too


def test_the_two_pros_also_read_the_projects_limits():
    import inspect
    assert "config_mod.load()" not in inspect.getsource(real_pros) and "config_mod.load()" not in inspect.getsource(real_agents.RealResearchers._run)
