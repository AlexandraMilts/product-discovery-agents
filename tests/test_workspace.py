"""The workspace: your data lives outside the code folder, and the command line writes nothing else into the code folder."""
import os
import subprocess
from pathlib import Path

import pytest

from discovery_team import cli, workspace
from discovery_team.config import ROOT

BRIEF = "# Brief: a test\n\n**Question:** Which scheduling tools do pottery studios use?\n\n## Questions\n- Q1. What do they cost?\n"


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv(workspace.ENV, str(tmp_path / "ws"))
    workspace.set_folder(str(tmp_path / "ws"), local_file=tmp_path / "local.toml")
    return tmp_path / "ws"


def code_folder_files():
    skip = {".venv", "__pycache__", ".pytest_cache", ".git"}
    return {str(p.relative_to(ROOT)) for p in ROOT.rglob("*") if not (set(p.relative_to(ROOT).parts) & skip)}


def test_with_nothing_set_it_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.delenv(workspace.ENV, raising=False)
    with pytest.raises(workspace.WorkspaceError, match="discovery workspace set"):
        workspace.folder(local_file=tmp_path / "none.toml")


def test_the_local_file_names_the_folder_and_the_environment_overrides_it(tmp_path, monkeypatch):
    monkeypatch.delenv(workspace.ENV, raising=False)
    local = tmp_path / "local.toml"
    folder = workspace.set_folder(str(tmp_path / "mine"), local_file=local)
    assert workspace.folder(local_file=local) == folder and {p.name for p in folder.iterdir()} == {"briefs", "projects", "checks"}
    monkeypatch.setenv(workspace.ENV, str(tmp_path / "other"))
    (tmp_path / "other").mkdir()
    assert workspace.folder(local_file=local) == (tmp_path / "other").resolve()


def test_a_folder_inside_or_around_the_code_folder_is_refused():
    for bad in (ROOT, ROOT / "projects", ROOT / "sub" / "deeper", ROOT.parent, Path(ROOT.anchor)):
        with pytest.raises(workspace.WorkspaceError):
            workspace.check_outside(bad)


def test_a_missing_or_damaged_setting_is_a_plain_message(tmp_path, monkeypatch):
    monkeypatch.delenv(workspace.ENV, raising=False)
    (tmp_path / "local.toml").write_text("workspace = [not valid", encoding="utf-8")
    with pytest.raises(workspace.WorkspaceError, match="could not be read"):
        workspace.folder(local_file=tmp_path / "local.toml")
    (tmp_path / "local.toml").write_text(f"workspace = '{tmp_path / 'gone'}'\n", encoding="utf-8")
    with pytest.raises(workspace.WorkspaceError, match="does not exist"):
        workspace.folder(local_file=tmp_path / "local.toml")


def test_the_local_setting_file_and_private_word_list_are_ignored_by_git():
    for name in ("local.toml", "private_words.txt", "projects/x/evidence.db", "checks/browser_check.json", "briefs/a.md"):
        assert subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0, name


def test_new_creates_the_project_in_the_workspace_and_writes_nothing_in_the_code_folder(ws, capsys):
    before = code_folder_files()
    assert cli.main(["new", "demo", "What do people pay for scheduling tools?"]) == 0
    assert (ws / "projects" / "demo" / "state.json").exists()
    assert code_folder_files() == before


def test_run_status_and_the_check_file_also_stay_in_the_workspace(ws):
    before = code_folder_files()
    cli.main(["new", "demo", "A question?"])
    cli.main(["run", "demo"]); cli.main(["status", "demo"])
    assert code_folder_files() == before


def test_a_command_with_no_workspace_stops_with_a_clear_message(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(workspace.ENV, raising=False)
    monkeypatch.setattr(workspace, "LOCAL_FILE", tmp_path / "no.toml")
    cli.main(["status", "demo"])
    assert "No workspace folder is set" in capsys.readouterr().out


def test_workspace_set_and_show_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(workspace.ENV, raising=False)
    monkeypatch.setattr(workspace, "LOCAL_FILE", tmp_path / "local.toml")
    assert cli.main(["workspace", "set", str(tmp_path / "data")]) == 0
    assert cli.main(["workspace", "show"]) == 0
    assert str(tmp_path / "data") in capsys.readouterr().out
    cli.main(["workspace", "set", str(ROOT / "inside")])
    assert "outside the code folder" in capsys.readouterr().out


# ---- discovery new --brief ---------------------------------------------------------------------------------------------
def test_the_brief_file_is_used_whole_from_the_start_and_survives_the_brief_step(ws, tmp_path):
    file = tmp_path / "my-brief.md"
    file.write_text(BRIEF, encoding="utf-8")
    assert cli.main(["new", "b1", "--brief", str(file)]) == 0
    root = ws / "projects" / "b1"
    assert (root / "brief.md").read_text(encoding="utf-8") == BRIEF
    import json
    assert json.loads((root / "state.json").read_text(encoding="utf-8"))["inputs"]["question"] == "Which scheduling tools do pottery studios use?"
    cli.main(["run", "b1"])  # the brief step must not overwrite it
    assert (root / "brief.md").read_text(encoding="utf-8") == BRIEF


def test_without_a_brief_file_the_brief_is_still_built_from_the_arguments(ws):
    cli.main(["new", "b2", "A plain question?", "--decision", "Go or not"])
    cli.main(["run", "b2"])
    text = (ws / "projects" / "b2" / "brief.md").read_text(encoding="utf-8")
    assert "**Question:** A plain question?" in text and "Go or not" in text


def test_a_missing_empty_or_questionless_brief_is_refused_before_anything_is_created(ws, tmp_path):
    empty = tmp_path / "e.md"; empty.write_text("  \n", encoding="utf-8")
    nolabel = tmp_path / "n.md"; nolabel.write_text("# Notes\nNo question line here.\n", encoding="utf-8")
    for args in (["new", "x1", "--brief", str(tmp_path / "missing.md")], ["new", "x2", "--brief", str(empty)], ["new", "x3", "--brief", str(nolabel)]):
        with pytest.raises(SystemExit):
            cli.main(args)
    assert not any((ws / "projects").iterdir())
    nolabel_ok = cli.main(["new", "x4", "A given question?", "--brief", str(nolabel)])
    assert nolabel_ok == 0 and (ws / "projects" / "x4" / "brief.md").read_text(encoding="utf-8").startswith("# Notes")


# ---- nothing depends on one industry --------------------------------------------------------------------------------
def test_the_example_brief_runs_end_to_end_with_the_practice_agents(ws, capsys):
    """An invented product in an industry the project was not built around, run from the brief file alone."""
    import json
    example = ROOT / "examples" / "pottery-studio-scheduling.md"
    assert cli.main(["new", "pottery", "--brief", str(example)]) == 0
    root = ws / "projects" / "pottery"
    assert (root / "brief.md").read_text(encoding="utf-8") == example.read_text(encoding="utf-8")
    for _ in range(30):  # run, and answer each waiting question the way a reviewer would
        cli.main(["run", "pottery"])
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
        if state["status"] in ("done", "ended"):
            break
        item = state["pending"][0]
        cli.main(["answer", "pottery", "0", "yes" if item["kind"] == "network" else "approve"])
    assert state["status"] == "done" and not state["pending"]
    reports = sorted(p.name for p in (root / "reports").glob("*.md"))
    assert len(reports) >= 3 and all((root / "reports" / r).stat().st_size > 20 for r in reports)
    assert (root / "brief.md").read_text(encoding="utf-8") == example.read_text(encoding="utf-8")  # still the owner's own words
