import json
import time

import pytest

from discovery_team import changelog
from discovery_team.agents import AgentResult, PracticeAgents
from discovery_team.limits import LimitReached
from discovery_team.runner import Runner
from tests.helpers import ask_for_a_card, cfg, drive, handson, make, read, spent, splitting


def agents_with(**behaviour):
    return PracticeAgents(behaviour=behaviour)


def calls(agents, role=None, step=None):
    return [c for c in agents.calls if (role is None or c[0] == role) and (step is None or c[1] == step)]


def test_a_clean_run_finishes_inside_the_budget_and_leaves_checkable_files(tmp_path):
    root = make(tmp_path)
    agents = PracticeAgents()
    status, runner = drive(root, agents)
    assert status == "done"
    assert len(agents.calls) == 16 and len(calls(agents, step=None)) == 16 and len([c for c in agents.calls if c[1].startswith("report_")]) == 4
    for name in ("competitors", "customers", "problems", "solutions"):
        assert (root / "reports" / f"{name}.md").exists()
    audit = Runner(root, PracticeAgents())
    assert audit.evidence.audit() == []
    audit.evidence.close()
    assert changelog.mismatches(runner.project) == ([], [])
    assert "NOT CLOSED" not in (root / "CHANGE_LOG.md").read_text(encoding="utf-8")


def test_nothing_runs_while_the_owner_has_not_answered(tmp_path):
    root = make(tmp_path)
    agents = PracticeAgents()
    runner = Runner(root, agents)
    assert runner.run() == "waiting_owner" and agents.calls == []  # waits for the network answer
    runner.answer(0, "yes")
    assert runner.run() == "waiting_owner"
    done = len(agents.calls)
    assert runner.state["pending"][0]["name"] == "stop_1"
    assert runner.run() == "waiting_owner" and len(agents.calls) == done  # running again changes nothing
    assert spent(root) == pytest.approx(0.25 * done)


def test_the_owner_can_end_the_project_at_a_stop(tmp_path):
    root = make(tmp_path)
    status, runner = drive(root, owner="end")
    assert status == "ended" and not read(root, "state.json")["pending"]


def test_a_stop_can_be_sent_back_only_once(tmp_path):
    root = make(tmp_path)
    agents = PracticeAgents()
    runner = Runner(root, agents)
    runner.run(); runner.answer(0, "yes"); runner.run()
    first = runner.answer(0, "send_back", "Look at the pricing again")
    assert "Sent back" in first
    runner.run()  # the one extra round
    assert len(calls(agents, step="pass2")) == 4  # the two researchers ran pass 2 twice
    assert runner.state["pending"][0]["name"] == "stop_1"
    assert "already sent back" in runner.answer(0, "send_back", "again")
    assert runner.answer(0, "approve") == "Approved."


def test_more_than_ten_companies_are_cut_and_the_cut_is_shown(tmp_path):
    def many(spec):
        names = [f"Company {i}" for i in range(14)]
        return AgentResult({"companies": names, "new_facts": 1, "candidates": [], "gaps": []}, 0.25)
    root = make(tmp_path)
    drive(root, agents_with(competitor_researcher=many))
    assert len(read(root, "work/companies.json")["list"]) == 10
    assert any("4 more companies" in g for g in read(root, "work/gaps.json")["list"])


def test_a_pass_that_adds_nothing_is_marked_as_ended_early(tmp_path):
    root = make(tmp_path)
    drive(root, agents_with(customer_researcher=lambda s: AgentResult({"new_facts": 0, "candidates": []}, 0.25)))
    assert any("added no new useful fact" in g for g in read(root, "work/gaps.json")["list"])


def test_problem_candidates_and_shaped_problems_are_capped(tmp_path):
    root = make(tmp_path)
    drive(root, agents_with(customer_researcher=lambda s: AgentResult(
        {"new_facts": 1, "candidates": [f"p{i}" for i in range(30)]}, 0.25)))
    assert len(read(root, "work/candidates.json")["list"]) == 15
    assert len(read(root, "work/problems.json")["list"]) == 5
    assert any("Only 5 are shaped" in g for g in read(root, "work/gaps.json")["list"])


def test_feedback_is_cut_to_ten_and_a_point_is_raised_only_once(tmp_path):
    root = make(tmp_path)
    drive(root)
    assert len(read(root, "work/pp_feedback.json")["items"]) == 10
    runner = Runner(root, PracticeAgents())
    again, dropped = runner._feedback([{"item": "cell 0", "problem": "insufficient", "needed": "x", "blocks": "y"}], "problem_pro")
    runner.evidence.close()
    assert again == [] and dropped == ["already raised once"]


def test_feedback_that_criticises_the_method_is_thrown_away(tmp_path):
    root = make(tmp_path)
    runner = Runner(root, PracticeAgents())
    good = {"item": "price cell", "problem": "unclear", "needed": "a source", "blocks": "comparison"}
    bad = [{"item": "x1", "problem": "unclear", "needed": "Your methodology was weak", "blocks": "y"},
           {"item": "x2", "problem": "insufficient", "needed": "you should have searched more", "blocks": "y"},
           {"item": "x3", "problem": "boring", "needed": "n", "blocks": "y"},
           {"item": "x4", "problem": "unclear"}]
    kept, dropped = runner._feedback([good] + bad, "problem_pro")
    runner.evidence.close()
    assert [k["item"] for k in kept] == ["price cell"] and len(dropped) == 4


def test_a_pro_that_is_never_satisfied_gets_no_third_pass(tmp_path):
    root = make(tmp_path)
    agents = agents_with(verdict="needs_more_work")
    status, _ = drive(root, agents)
    assert status == "done"
    assert len(calls(agents, step="pass1")) == 2 and len(calls(agents, step="pass2")) == 2
    assert len(calls(agents, step="pass3")) == 0
    assert read(root, "work/verdict.json")["verdict"] == "accept_with_gaps"
    assert any("not satisfied" in g or "Left open" in g for g in read(root, "work/gaps.json")["list"])


def test_solution_pro_gets_at_most_two_feedback_rounds(tmp_path):
    root = make(tmp_path)
    agents = agents_with(never_satisfied=True)
    status, _ = drive(root, agents)
    assert status == "done" and len(calls(agents, step="solution_check")) == 2
    assert any("Solution PRO feedback still open" in g for g in read(root, "work/gaps.json")["list"])


def test_the_checker_gets_one_fix_round_and_the_report_goes_out_with_a_warning(tmp_path):
    root = make(tmp_path)
    agents = agents_with(checker_issues=["claim 3 is not supported"])
    status, _ = drive(root, agents)
    assert status == "done"
    assert len(calls(agents, step="fix")) == 3 and len(calls(agents, step="checker_recheck")) == 3
    assert "WARNING" in (root / "reports" / "problems.md").read_text(encoding="utf-8")


def test_ranking_and_recommendations_are_removed_from_solutions(tmp_path):
    root = make(tmp_path)
    drive(root, agents_with(solution_pro=lambda s: AgentResult(
        {"options": [{"problem": "p", "text": "t", "rank": 1, "recommendation": "build this"}]}, 0.25)
        if s.step == "solutions" else AgentResult({"feedback": []}, 0.25)))
    assert read(root, "work/solutions.json")["options"] == [{"problem": "p", "text": "t"}]


def test_a_report_over_900_words_is_split_and_the_rest_is_saved(tmp_path):
    root = make(tmp_path)
    runner = Runner(root, PracticeAgents())
    runner._report("competitors", " ".join(f"w{i}" for i in range(1000)))
    runner.evidence.close()
    main = (root / "reports/competitors.md").read_text(encoding="utf-8")
    assert len(main.split()) <= 900 + 12 and "competitors_detail.md" in main
    assert len((root / "reports/competitors_detail.md").read_text(encoding="utf-8").split()) > 100


# ---- money and limits ------------------------------------------------------
def test_a_crashed_call_is_charged_in_full_and_the_run_carries_on_with_a_gap(tmp_path):
    root = make(tmp_path)
    status, _ = drive(root, agents_with(competitor_researcher="crash"))
    data = read(root, "budget.json")
    crashed = [c for c in data["calls"] if c["note"].startswith("Crashed")]
    assert status == "done" and crashed and all(c["cost"] == c["amount"] for c in crashed)
    assert any("failed" in g for g in read(root, "work/gaps.json")["list"])


def test_two_failed_calls_in_a_row_stop_the_run_before_more_money_is_burned(tmp_path):
    root = make(tmp_path)
    agents = PracticeAgents(behaviour={"competitor_researcher": "crash", "customer_researcher": "crash"})
    status, _ = drive(root, agents)
    state = read(root, "state.json")
    assert status == "stopped_limit" and "consecutive_failures_max" in state["stop_reason"]
    assert len(agents.calls) == 2  # it did not carry on and pay for more


def test_one_failure_between_good_calls_does_not_stop_the_run(tmp_path):
    root = make(tmp_path)
    status, _ = drive(root, agents_with(competitor_researcher="crash"))
    assert status == "done"


@pytest.mark.parametrize("mode", ["no_cost", "zero_cost"])
def test_a_call_with_no_cost_is_charged_in_full(tmp_path, mode):
    root = make(tmp_path)
    drive(root, agents_with(customer_researcher=mode))
    data = read(root, "budget.json")
    odd = [c for c in data["calls"] if c["role"] == "customer_researcher"]
    assert odd and all(c["cost"] == c["amount"] for c in odd)


def test_a_call_that_takes_too_long_is_cut_off_and_charged_in_full(tmp_path):
    root = make(tmp_path, config=cfg(max_minutes_per_call=0.01))
    start = time.time()
    status, _ = drive(root, agents_with(customer_researcher="slow"))
    assert status == "done" and time.time() - start < 60
    slow = [c for c in read(root, "budget.json")["calls"] if "Timed out" in c["note"]]
    assert slow and all(c["cost"] == c["amount"] for c in slow)


def test_when_the_money_runs_out_it_stops_saves_and_says_what_is_missing(tmp_path):
    root = make(tmp_path, config=cfg(project_budget_usd=3, report_reserve_usd=0.5, budget_warning_usd=2))
    status, runner = drive(root, PracticeAgents(cost=0.6))
    state = read(root, "state.json")
    assert spent(root) <= 3 + 1e-9
    assert (root / "CHANGE_LOG.md").exists() and (root / "evidence.csv").exists()
    assert status in ("done", "stopped_limit")
    if status == "stopped_limit":
        assert "Missing because of this" in state["stop_reason"] and "allow-more" in state["stop_reason"]
    else:
        assert any("ran out" in g for g in read(root, "work/gaps.json")["list"])


def test_only_a_typed_owner_command_allows_more_and_it_is_logged(tmp_path):
    root = make(tmp_path, config=cfg(project_budget_usd=1.0, report_reserve_usd=0.2, budget_warning_usd=0.8))
    status, runner = drive(root, PracticeAgents(cost=0.5))
    assert status in ("stopped_limit", "done")
    runner = Runner(root, PracticeAgents())
    before = runner.config["limits"]["project_budget_usd"]
    runner.allow_more("project_budget_usd", 5)
    runner.evidence.close()
    logged = [json.loads(line) for line in (root / "owner_commands.jsonl").read_text(encoding="utf-8").splitlines()]
    assert logged[-1]["command"] == "allow-more" and logged[-1]["was"] == before and logged[-1]["now"] == before + 5


def test_the_same_call_four_times_is_blocked(tmp_path):
    root = make(tmp_path)
    runner = Runner(root, PracticeAgents())
    for _ in range(3):
        runner.call("checker", "x", {"same": 1})
    with pytest.raises(LimitReached):
        runner.call("checker", "x", {"same": 1})
    runner.call("checker", "x", {"same": 2})  # different input is fine
    runner.evidence.close()


def test_a_stop_request_ends_the_run_safely_and_resume_carries_on(tmp_path):
    root = make(tmp_path)

    def ask_to_stop(spec):  # the owner types 'discovery stop' in another window during a call
        spec.evidence.project.write_text("stop.flag", "x")
        return AgentResult({"companies": ["A"], "new_facts": 1, "candidates": [], "gaps": []}, 0.25)

    agents = agents_with(competitor_researcher=ask_to_stop)
    runner = Runner(root, agents)
    runner.state["network_ok"] = True
    status = runner.run()
    assert ("customer_researcher", "pass1") not in agents.calls  # no new call starts after the request
    runner.evidence.close()
    assert status == "stopped" and "resume" in read(root, "state.json")["stop_reason"]
    status, _ = drive(root)
    assert status == "done"
    assert not (root / "stop.flag").exists()


def test_a_second_runner_on_a_running_project_is_refused(tmp_path):
    from discovery_team.store import AlreadyRunning, ProjectLock
    root = make(tmp_path)
    a, b = Runner(root, PracticeAgents()), Runner(root, PracticeAgents())
    with ProjectLock(a.project):
        with pytest.raises(AlreadyRunning):
            b.run()
    a.evidence.close(); b.evidence.close()


def test_an_unpriced_model_stops_the_run_before_any_spend(tmp_path):
    config = cfg()
    config["models"]["competitor_researcher"] = "claude-unknown-1"
    root = make(tmp_path, config=config)
    status, _ = drive(root)
    assert status == "stopped_limit" and spent(root) == 0


# ---- the change log --------------------------------------------------------
def test_the_change_log_lists_a_window_a_login_and_a_stray_file(tmp_path):
    root = make(tmp_path)
    runner = Runner(root, PracticeAgents())
    p = runner.project
    p.record("window_opened", id="w1", site="acme.invalid")
    p.write_text("trial_logins/acme.json", "{}")
    p.record("login_saved", vendor="acme", path="trial_logins/acme.json")
    (root / "stray.txt").write_text("not from the runner")
    text = changelog.build(p)
    assert "NOT CLOSED" in text and "NOT DELETED" in text and "WARNING: in the folder but not in the journal: stray.txt" in text
    (root / "stray.txt").unlink()
    runner.evidence.close()
    status, final = drive(root)
    log = (root / "CHANGE_LOG.md").read_text(encoding="utf-8")
    assert "NOT CLOSED" not in log and "NOT DELETED" not in log and not (root / "trial_logins/acme.json").exists()
    assert changelog.mismatches(final.project) == ([], [])


def test_files_the_owner_pastes_in_are_noted_and_changes_to_them_are_shown(tmp_path):
    root = make(tmp_path)
    (root / "paste_in").mkdir(exist_ok=True)
    (root / "paste_in/thread.txt").write_text("https://forum.invalid/x\nhello", encoding="utf-8")
    r = Runner(root, PracticeAgents()); r.evidence.close()  # notes the owner's file
    (root / "paste_in/thread.txt").write_text("changed", encoding="utf-8")
    status, final = drive(root)
    log = (root / "CHANGE_LOG.md").read_text(encoding="utf-8")
    assert "paste_in\\thread.txt" in log.split("## Files changed")[1].split("## Files deleted")[0] \
        or "paste_in/thread.txt" in log.split("## Files changed")[1].split("## Files deleted")[0]
    assert "WARNING" not in log


def test_only_the_project_folder_is_written(tmp_path):
    root = make(tmp_path)
    before = {p for p in tmp_path.rglob("*") if p.is_file()}
    drive(root)
    outside = {p for p in tmp_path.rglob("*") if p.is_file()} - before
    assert all(root in p.parents for p in outside)


# ---- review after every stage ---------------------------------------------
def reviewing():
    config = cfg()
    config["settings"]["review_each_stage"] = True
    return config


def test_the_run_pauses_for_the_owner_after_every_stage_and_spends_nothing_while_paused(tmp_path):
    from discovery_team.runner import REVIEWS
    root = make(tmp_path, config=reviewing())
    agents = PracticeAgents()
    runner = Runner(root, agents)
    seen = []
    for _ in range(40):
        status = runner.run()
        pending = runner.state["pending"]
        if status != "waiting_owner" or not pending:
            break
        item = pending[0]
        if item["kind"] == "review":
            seen.append(item["name"])
            before = (len(agents.calls), spent(root))
            assert runner.run() == "waiting_owner" and (len(agents.calls), spent(root)) == before  # paused means paused
            assert item["read"], "the owner is told what to read"
        runner.answer(0, "yes" if item["kind"] == "network" else "approve")
    assert status == "done" and seen == [r for r in REVIEWS if r not in ("access_plan", "hands_on")]  # those two are off


def test_the_owner_can_end_the_project_at_a_review(tmp_path):
    root = make(tmp_path, config=reviewing())
    runner = Runner(root, PracticeAgents())
    runner.run()
    assert runner.state["pending"][0]["kind"] == "review"
    with pytest.raises(ValueError):
        runner.answer(0, "maybe")  # only approve or end
    assert runner.state["pending"]  # a bad answer changes nothing
    assert "ended" in runner.answer(0, "end")
    assert read(root, "state.json")["status"] == "ended"


def test_a_review_survives_a_restart_without_asking_twice(tmp_path):
    root = make(tmp_path, config=reviewing())
    Runner(root, PracticeAgents()).run()
    again = Runner(root, PracticeAgents())
    again.run()
    assert [p["name"] for p in again.state["pending"] if p["kind"] == "review"] == ["brief"]


# ---- the owner's choice: Sonnet 5.6 everywhere, no Checker -----------------------------------
def test_with_the_shipped_settings_the_checker_is_never_called_and_every_agent_is_sonnet(tmp_path):
    from tests.helpers import shipped
    config = shipped()
    assert config["settings"]["checker_enabled"] is False
    assert set(config["models"].values()) == {"claude-sonnet-5-6"}
    assert config["budget"]["split"]["checker"] == 0
    root = make(tmp_path, config=config)
    agents = PracticeAgents(behaviour={"checker_issues": ["this would be a problem"]})
    drive(root, agents)
    roles = {role for role, _ in agents.calls}
    assert "checker" not in roles and {"competitor_researcher", "customer_researcher", "problem_pro", "solution_pro"} <= roles
    for name in ("competitors", "customers", "problems", "solutions"):
        text = (root / "reports" / f"{name}.md").read_text(encoding="utf-8")
        assert text.startswith("> NOT MACHINE-CHECKED") and "WARNING" not in text
    assert read(root, "state.json")["status"] == "done"


def test_when_the_checker_is_switched_on_again_it_still_works(tmp_path):
    root = make(tmp_path, config=cfg())
    agents = PracticeAgents()
    drive(root, agents)
    assert "checker" in {role for role, _ in agents.calls}
    assert "NOT MACHINE-CHECKED" not in (root / "reports" / "competitors.md").read_text(encoding="utf-8")


def test_the_money_the_checker_would_have_had_is_shared_by_the_others():
    from tests.helpers import shipped
    split = shipped()["budget"]["split"]
    assert round(sum(split.values()), 6) == 0.90 and split["competitor"] > 0.45  # same 90% pots, 10% reserve


# ---- one small call per company ----------------------------------------------------------------
def test_the_competitor_pass_is_a_scout_then_one_call_per_company(tmp_path):
    root = make(tmp_path, config=splitting())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co", "C Co"]})
    drive(root, agents)
    steps = [s for r, s in agents.calls if r == "competitor_researcher"]
    assert steps == ["pass1_scout", "pass1_company", "pass1_company", "pass1_company",
                     "pass2_company", "pass2_company", "pass2_company"]
    assert (root / "work" / "competitor_researcher_pass1.json").exists()
    assert read(root, "state.json")["status"] == "done"


def test_the_scout_cannot_start_more_companies_than_the_limit(tmp_path):
    root = make(tmp_path, config=splitting(companies_max=2))
    agents = PracticeAgents(behaviour={"scout_companies": [f"Co {i}" for i in range(9)]})
    drive(root, agents)
    assert [s for r, s in agents.calls if r == "competitor_researcher"].count("pass1_company") == 2
    assert "7 more companies were found" in json.dumps(read(root, "work/gaps.json"))


def test_one_failed_company_costs_one_company_and_the_rest_are_kept(tmp_path):
    root = make(tmp_path, config=splitting())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co", "C Co"]})
    real_run = agents.run

    def run(spec):
        if spec.step == "pass1_company" and spec.input.get("company") == "B Co":
            agents.calls.append((spec.role, spec.step))
            raise RuntimeError("boom")
        return real_run(spec)
    agents.run = run
    drive(root, agents)
    gaps = json.dumps(read(root, "work/gaps.json"))
    assert "B Co: pass 1 failed" in gaps
    assert (root / "work" / "competitor_researcher_pass1_00.json").exists() and (root / "work" / "competitor_researcher_pass1_02.json").exists()
    assert not (root / "work" / "competitor_researcher_pass1_01.json").exists()
    paid = [c for c in read(root, "budget.json")["calls"] if "boom" in c["note"] or "Crashed" in c["note"]]
    assert len(paid) == 1


def test_a_restart_never_researches_a_finished_company_again(tmp_path):
    root = make(tmp_path, config=splitting())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co"]})
    runner = Runner(root, agents)
    runner.run()  # as far as the first stop (practice network question)
    drive(root, agents)
    again = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co"]})
    drive(root, again)  # a second full drive of a finished project calls nobody
    assert again.calls == []
    calls = [s for r, s in agents.calls if r == "competitor_researcher"]
    assert calls.count("pass1_scout") == 1 and calls.count("pass1_company") == 2 and calls.count("pass2_company") == 2


def test_the_competitor_money_is_shared_by_every_planned_call():
    from tests.helpers import shipped
    config = shipped()
    config["limits"]["companies_max"] = 4
    r = Runner.__new__(Runner)
    r.config = config
    assert r._planned("competitor") == 9 and r._planned("customer") == 2


def test_sending_the_stop_back_reruns_every_company_not_just_the_summary(tmp_path):
    root = make(tmp_path, config=splitting())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co"]})
    runner = Runner(root, agents)
    for _ in range(40):
        status = runner.run()
        item = runner.state["pending"][0] if runner.state["pending"] else None
        if item is None:
            break
        if item["kind"] == "stop" and item["name"] == "stop_1":
            before = [s for r, s in agents.calls if s == "pass2_company"]
            runner.answer(0, "send_back", "please look at pricing again")
            runner.run()
            after = [s for r, s in agents.calls if s == "pass2_company"]
            assert len(after) == len(before) + 2  # both companies were researched again
            return
        runner.answer(0, "yes" if item["kind"] == "network" else "approve")
    raise AssertionError("never reached stop 1")


# ---- phase 4: access plan and hands-on testing (off unless the owner turns them on) -----------------------------
def test_with_hands_on_switched_off_neither_step_does_anything(tmp_path):
    root = make(tmp_path, config=splitting())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co"]})
    drive(root, agents)
    assert not {s for r, s in agents.calls} & {"access_plan", "hands_on"}
    assert not (root / "approvals.jsonl").exists()


def test_with_hands_on_on_the_run_waits_for_the_card_and_tests_only_what_the_owner_approved(tmp_path):
    root = make(tmp_path, config=handson())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co", "B Co"], "competitor_researcher": ask_for_a_card("A Co")})
    runner = Runner(root, agents)
    seen_card = False
    for _ in range(60):
        status = runner.run()
        item = runner.state["pending"][0] if runner.state["pending"] else None
        if item is None:
            break
        if item["kind"] == "card":
            seen_card = True
            assert not [c for c in agents.calls if c[1] == "hands_on"]  # nothing is tested before the owner answers
            runner.answer(0, "yes")
        else:
            runner.answer(0, "yes" if item["kind"] == "network" else "approve")
    assert seen_card and status == "done"
    tested = [c for c in agents.calls if c[1] == "hands_on"]
    assert tested == [("hands_on_tester", "hands_on")]  # only A Co, which was approved
    gaps = json.dumps(read(root, "work/gaps.json"))
    assert "B Co: no hands-on test (no approval from the owner)" in gaps


def test_a_no_to_the_card_means_no_hands_on_test_at_all(tmp_path):
    root = make(tmp_path, config=handson())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co"], "competitor_researcher": ask_for_a_card("A Co")})
    runner = Runner(root, agents)
    for _ in range(60):
        status = runner.run()
        item = runner.state["pending"][0] if runner.state["pending"] else None
        if item is None:
            break
        runner.answer(0, "no" if item["kind"] == "card" else ("yes" if item["kind"] == "network" else "approve"))
    assert status == "done" and not [c for c in agents.calls if c[1] == "hands_on"]


def test_the_competitor_money_includes_the_planned_hands_on_calls():
    r = Runner.__new__(Runner)
    r.config = handson(companies_max=4)
    assert r._planned("competitor") == 9 + 1 + 4


def test_answering_a_card_twice_after_a_crash_keeps_the_first_answer(tmp_path):
    root = make(tmp_path, config=handson())
    agents = PracticeAgents(behaviour={"scout_companies": ["A Co"], "competitor_researcher": ask_for_a_card("A Co", ("A Co",))})
    runner = Runner(root, agents)
    for _ in range(40):
        runner.run()
        item = runner.state["pending"][0] if runner.state["pending"] else None
        if item and item["kind"] == "card":
            break
        runner.answer(0, "yes" if item["kind"] == "network" else "approve")
    card_id = item["id"]
    runner.approvals.decide(card_id, "yes")  # the answer was saved, then the run died before clearing the item
    again = Runner(root, PracticeAgents())
    assert again.state["pending"] and again.state["pending"][0]["kind"] == "card"
    assert "already answered (yes)" in again.answer(0, "no")  # a different second answer does not change it
    assert again.approvals.answered(card_id) == "yes" and not again.state["pending"]


class FailingAgents(PracticeAgents):
    def __init__(self, roles):
        super().__init__()
        self.roles = roles

    def run(self, spec):
        if spec.role in self.roles:
            self.calls.append((spec.role, spec.step))
            return AgentResult({"failed": True, "reason": "the answer was not valid JSON"}, 0.01, "failed")
        return super().run(spec)


def test_a_failed_pro_call_is_a_listed_gap_and_the_run_still_finishes(tmp_path):
    root = make(tmp_path)
    status, _ = drive(root, FailingAgents({"problem_pro"}))
    assert status == "done"
    gaps = " | ".join(read(root, "work/gaps.json")["list"])
    for step in ("pp_feedback", "pp_verdict", "problem_list"):
        assert f"problem_pro / {step} failed (the answer was not valid JSON)" in gaps


def test_failed_results_in_a_row_trip_the_circuit_breaker_even_though_they_returned_normally(tmp_path):
    root = make(tmp_path)
    status, _ = drive(root, FailingAgents({"problem_pro", "competitor_researcher", "customer_researcher", "solution_pro"}))
    assert status == "stopped_limit" and "consecutive_failures_max" in read(root, "state.json")["stop_reason"]
