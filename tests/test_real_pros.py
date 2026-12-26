"""Free tests of the two PROs' checks. The AI's answer is faked, so we can feed it bad answers on purpose. No AI call is made."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from discovery_team import real_pros
from discovery_team.agents import CallSpec
from discovery_team.evidence import Evidence
from discovery_team.real_pros import NO_SESSION_FILES, ProRunner, check_feedback, check_problems, fact_lines, solid
from discovery_team.store import Project
from tests.helpers import cfg

PAGES = {
    "https://forum-a.invalid/t1": "I lose my files every time I sync. Third time this month.",
    "https://forum-b.invalid/t2": "Sync keeps deleting my work, I am so tired of it.",
    "https://blog-c.invalid/t3": "We stopped using it because sync destroyed our folder.",
    "https://acme.invalid/pricing": "Pro plan: 12 dollars a month, billed yearly.",
}
EXCERPTS = ["I lose my files every time I sync", "Sync keeps deleting my work", "sync destroyed our folder", "Pro plan: 12 dollars a month"]


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "p"; root.mkdir()
    (root / "work").mkdir()
    project = Project(root)
    ev = Evidence(project)
    ids = []
    for (addr, text), excerpt, kind, published in zip(PAGES.items(), EXCERPTS,
                                                      ["user_report"] * 3 + ["vendor_claim"], ["2026-06-01", "2026-05-01", "unknown", "2026-05-01"]):
        snap = ev.save_snapshot(addr, text, "forum" if kind == "user_report" else "pricing")
        ids.append(ev.save_fact(kind=kind, statement=f"Statement about {excerpt[:12]}.".replace("'", ""), subject="Acme", snapshot=snap,
                                excerpt=excerpt, published=published, agent="x", pass_no=1))
    yield project, ev, ids
    ev.close()


def spec(world, step, **inp):
    project, ev, _ = world
    return CallSpec(role="problem_pro", step=step, model="claude-sonnet-5-6", cap_usd=1, max_turns=2, timeout_s=30,
                    input=inp, evidence=ev, project=project, brief="Question: why do people leave Acme? Day rate not given.")


def fake(monkeypatch, answer, cost=0.01, error=False):
    seen = {}

    async def ask(self, s, system, prompt):
        seen.update(system=system, prompt=prompt)
        result = SimpleNamespace(total_cost_usd=cost, is_error=error, subtype="error_max_turns" if error else "success",
                                 terminal_reason="x", stop_reason="end_turn")
        return (answer if isinstance(answer, str) else json.dumps(answer)), result, 0
    monkeypatch.setattr(ProRunner, "_ask", ask)
    return seen


def test_the_pros_get_no_tools_and_no_session_files_are_saved():
    assert NO_SESSION_FILES == {"no-session-persistence": None}


def test_a_problem_that_cites_an_invented_fact_loses_that_citation(world):
    _, ev, ids = world
    known = {f["id"] for f in ev.facts()}
    items, dropped = check_problems([{"title": "Sync deletes files", "evidence": [ids[0], "F9999", "not an id"],
                                      "competitors": "invented", "journey": [{"step": "sync", "evidence": ["F8888", ids[1]]}]}],
                                    ev, known, 5)
    p = items[0]
    assert p["evidence"] == [ids[0]] and p["competitors"] == "unknown" and p["journey"][0]["evidence"] == [ids[1]]
    assert set(dropped) >= {"F9999", "not an id", "F8888"}


def test_solid_is_decided_by_code_from_the_saved_reports_not_by_the_model(world):
    _, ev, ids = world
    known = {f["id"] for f in ev.facts()}
    claimed = [{"title": "T", "evidence": ids[:3], "solid": True, "reports": 99}]
    out = check_problems(claimed, ev, known, 5)[0][0]
    assert out["solid"] is True and out["reports"] == 3 and out["sources"] == 3 and out["recent"] == 2
    # two reports only, or only one source, or nothing recent: never solid
    assert check_problems([{"title": "T", "evidence": ids[:2]}], ev, known, 5)[0][0]["solid"] is False
    assert check_problems([{"title": "T", "evidence": [ids[2], ids[3], ids[3]]}], ev, known, 5)[0][0]["solid"] is False
    assert solid(ev, [ids[3]])["reports"] == 0  # a vendor claim is not a customer report


def test_excerpt_only_reports_do_not_count_toward_solid(world):
    project, ev, ids = world
    snap = ev.save_snapshot("https://search.invalid/q", "I lose my files too, every day.", "search_result")
    weak = ev.save_fact(kind="user_report", statement="Another person lost files.", subject="Acme", snapshot=snap,
                        excerpt="I lose my files too", published="2026-06-01", agent="x", pass_no=1, strength="excerpt_only")
    assert solid(ev, [ids[0], ids[1], weak])["solid"] is False


def test_the_number_of_problems_is_capped_and_blank_ones_are_dropped(world):
    _, ev, ids = world
    known = {f["id"] for f in ev.facts()}
    items, dropped = check_problems([{"title": f"P{i}", "evidence": [ids[0]]} for i in range(9)] + [{"title": " "}, 5], ev, known, 5)
    assert len(items) == 5
    items, dropped = check_problems([{"title": " "}, 5], ev, set(), 5)
    assert items == [] and len(dropped) == 2


def test_feedback_is_trimmed_to_the_allowed_number_of_points(world):
    out = check_feedback([{"item": str(i), "problem": "unclear", "needed": "x" * 900, "blocks": "y"} for i in range(30)] + ["junk"], 10)
    assert len(out) == 10 and len(out[0]["needed"]) == 300


def test_the_facts_shown_to_the_agent_mark_weak_ones_and_keep_ids(world):
    _, ev, ids = world
    text, known = fact_lines(ev)
    assert known == set(ids) and f"[{ids[2]}]" in text and "WEAK: undated" in text
    assert "ignore" not in text.lower()


def test_a_feedback_call_returns_checked_feedback_and_the_real_cost(world, monkeypatch):
    seen = fake(monkeypatch, {"feedback": [{"item": "sync", "problem": "insufficient", "needed": "more", "blocks": "list"}]}, cost=0.02)
    out = ProRunner(None).run(spec(world, "pp_feedback"))
    assert out.cost_usd == 0.02 and out.output["feedback"][0]["problem"] == "insufficient"
    assert "[F0001]" in seen["prompt"] and "Question: why do people leave Acme" in seen["prompt"]
    assert "Never comment on how the research was done" in seen["system"]


def test_a_verdict_outside_the_two_allowed_words_becomes_accept_with_gaps(world, monkeypatch):
    fake(monkeypatch, {"verdict": "reject everything", "open": ["a"]})
    assert ProRunner(None).run(spec(world, "pp_verdict")).output["verdict"] == "accept_with_gaps"
    fake(monkeypatch, {"verdict": "accept", "open": []})
    assert ProRunner(None).run(spec(world, "pp_verdict")).output["verdict"] == "accept"


def test_a_report_with_an_invented_fact_id_has_it_removed_and_listed(world, monkeypatch):
    _, ev, ids = world
    fake(monkeypatch, {"text": f"## Facts\n- [{ids[0]}] real. [F7777] made up."})
    out = ProRunner(None).run(spec(world, "report_problems", material={})).output
    assert f"[{ids[0]}]" in out["text"] and "F7777" not in out["text"] and "unknown fact removed" in out["text"]
    assert out["dropped"] == ["F7777"]


@pytest.mark.parametrize("answer,error,why", [("sorry, I cannot do that", False, "not valid JSON"), ("{}", True, "error_max_turns"),
                                              ("[1, 2]", False, "not valid JSON")])
def test_a_bad_or_cut_off_answer_is_a_failure_and_still_costs_what_it_cost(world, monkeypatch, answer, error, why):
    fake(monkeypatch, answer, cost=0.04, error=error)
    out = ProRunner(None).run(spec(world, "problem_list", candidates=[]))
    assert out.output["failed"] and why in out.output["reason"] and out.cost_usd == 0.04


def test_solutions_keep_the_given_order_and_nothing_is_added_that_ranks(world, monkeypatch):
    fake(monkeypatch, {"options": [{"problem": "B", "name": "x"}, {"problem": "A", "name": "y"}, {"name": "no problem named"}, "junk"]})
    out = ProRunner(None).run(spec(world, "solutions", problems=[{"title": "B"}, {"title": "A"}])).output
    assert [o["problem"] for o in out["options"]] == ["B", "A"]


def test_no_day_rate_in_the_brief_tells_the_writer_to_show_effort_only(world, monkeypatch):
    seen = fake(monkeypatch, {"options": []})
    ProRunner(None).run(spec(world, "solutions", problems=[]))
    assert "show effort only" in seen["system"]


def test_the_jobs_forbid_ranking_and_cover_every_runner_step():
    steps = {"pp_feedback", "pp_verdict", "problem_list", "problem_revise", "solution_check", "solutions",
             "report_competitors", "report_customers", "report_problems", "report_solutions"}
    assert steps <= set(real_pros.JOBS)
    assert "do NOT rank" in real_pros.JOBS["solutions"] or "Do NOT rank" in real_pros.JOBS["solutions"]
    assert "Never comment" in real_pros.JOBS["pp_feedback"] and "never the method" in real_pros.JOBS["solution_check"].lower()


def reports(ev, host, dates, start=0):
    out = []
    for i, d in enumerate(dates):
        text = f"Person {start + i} says the sync lost their files on {host}."
        snap = ev.save_snapshot(f"https://{host}/post{start + i}", text, "forum")
        out.append(ev.save_fact(kind="user_report", statement=f"Person {start + i} lost files.", subject="Acme", snapshot=snap,
                                excerpt=f"Person {start + i} says the sync lost their files", published=d, agent="x", pass_no=1))
    return out


def test_three_reports_from_one_source_are_not_solid(world):
    _, ev, _ = world
    ids = reports(ev, "one.invalid", ["2026-06-01"] * 3, start=10)
    assert solid(ev, ids) == {"solid": False, "reports": 3, "sources": 1, "recent": 3}


def test_three_reports_in_two_sources_that_are_all_old_or_undated_are_not_solid(world):
    _, ev, _ = world
    ids = reports(ev, "a.invalid", ["2020-01-01", "unknown"], start=20) + reports(ev, "b.invalid", ["2019-05-05"], start=30)
    assert solid(ev, ids) == {"solid": False, "reports": 3, "sources": 2, "recent": 0}
    one_recent = ids[:2] + reports(ev, "b.invalid", ["2026-05-05"], start=40)
    assert solid(ev, one_recent)["solid"] is True


def test_a_problem_with_no_valid_evidence_is_not_listed_and_the_reason_is_kept(world):
    _, ev, ids = world
    known = {f["id"] for f in ev.facts()}
    items, dropped = check_problems([{"title": "priority_reason_placeholder"}, {"title": "Made up", "evidence": ["F9999"]},
                                     {"title": "Real", "evidence": [ids[0]], "priority": "urgent!!"}], ev, known, 5)
    assert [p["title"] for p in items] == ["Real"] and items[0]["priority"] == "not set"
    assert any("no valid evidence" in d and "priority_reason_placeholder" in d for d in dropped)


def test_an_option_for_a_problem_not_on_the_list_is_dropped_and_the_rest_follow_problem_order(world, monkeypatch):
    fake(monkeypatch, {"options": [{"problem": "b problem", "name": "1"}, {"problem": "Invented", "name": "2"},
                                   {"problem": "A Problem", "name": "3"}, {"problem": "A Problem", "name": "4"}]})
    out = ProRunner(None).run(spec(world, "solutions", problems={"list": [{"title": "A problem"}, {"title": "B problem"}]})).output
    assert [o["name"] for o in out["options"]] == ["3", "4", "1"] and len(out["dropped"]) == 1 and "Invented" in out["dropped"][0]
