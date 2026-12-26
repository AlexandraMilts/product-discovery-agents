import threading

import pytest

from discovery_team import config as C
from discovery_team.budget import Budget, BudgetExhausted, ModelNotPriced
from discovery_team.limits import Counters, LimitReached
from discovery_team.store import AlreadyRunning, DamagedFile, OutsideProject, Project, ProjectLock
from tests.helpers import cfg, read


def project(tmp_path):
    root = tmp_path / "p"
    root.mkdir()
    return Project(root)


# ---- files ---------------------------------------------------------------
@pytest.mark.parametrize("bad", ["../x.txt", "..\\x.txt", "C:/x.txt", "/etc/x", "a/../../x", "D:\\other\\x"])
def test_nothing_is_written_outside_the_project(tmp_path, bad):
    with pytest.raises(OutsideProject):
        project(tmp_path).write_text(bad, "x")


def test_a_crash_mid_write_keeps_the_old_file(tmp_path):
    p = project(tmp_path)
    p.write_json("a.json", {"v": 1})

    def boom(point):
        if point.startswith("before replace"):
            raise RuntimeError("power cut")
    crashing = Project(p.root, fault=boom)
    with pytest.raises(RuntimeError):
        crashing.write_json("a.json", {"v": 2})
    assert read(p.root, "a.json") == {"v": 1}
    crashing.clear_temp()
    assert not list(p.root.glob("*.tmp~"))


def test_a_cut_off_line_in_a_log_is_ignored_and_the_next_line_is_safe(tmp_path):
    p = project(tmp_path)
    p.append_jsonl("x.jsonl", {"a": 1})
    with open(p.path("x.jsonl"), "ab") as h:
        h.write(b'{"a": 2')  # cut off
    p.append_jsonl("x.jsonl", {"a": 3})
    assert [r["a"] for r in p.read_jsonl("x.jsonl")] == [1, 3]


def test_a_damaged_state_file_stops_everything_with_a_plain_message(tmp_path):
    p = project(tmp_path)
    p.path("s.json").write_text("{not json")
    with pytest.raises(DamagedFile):
        p.read_json("s.json")


def test_second_run_on_the_same_project_is_refused(tmp_path):
    p = project(tmp_path)
    with ProjectLock(p):
        with pytest.raises(AlreadyRunning):
            with ProjectLock(Project(p.root)):
                pass
    with ProjectLock(p):  # free again afterwards
        pass


# ---- limits ----------------------------------------------------------------
def test_a_limit_stops_the_extra_use_and_survives_a_restart(tmp_path):
    p = project(tmp_path)
    c = Counters(p, {"x": 2})
    c.use("x"); c.use("x")
    with pytest.raises(LimitReached):
        c.use("x")
    again = Counters(Project(p.root), {"x": 2})  # restart
    assert again.used("x") == 2
    with pytest.raises(LimitReached):
        again.use("x")


def test_the_same_work_counts_once_even_if_it_runs_twice(tmp_path):
    c = Counters(project(tmp_path), {"x": 1})
    c.use_once("x", "", "pass1"); c.use_once("x", "", "pass1")
    assert c.used("x") == 1
    with pytest.raises(LimitReached):
        c.use_once("x", "", "pass2")


def test_only_the_owner_command_can_raise_a_limit():
    config = cfg()
    raised = C.with_more(config, "companies_max", 2)
    assert raised["limits"]["companies_max"] == 12 and config["limits"]["companies_max"] == 10
    with pytest.raises(C.ConfigError):
        C.with_more(config, "no_such_limit", 1)
    with pytest.raises(C.ConfigError):
        C.with_more(config, "companies_max", 1.5)
    with pytest.raises(C.ConfigError):
        C.with_more(config, "companies_max", -1)


def test_a_config_that_spends_more_than_the_budget_is_refused():
    bad = cfg()
    bad["budget"]["split"]["competitor"] = 0.9
    with pytest.raises(C.ConfigError):
        C.check(bad)


# ---- budget ----------------------------------------------------------------
def budget(tmp_path, **limits):
    p = project(tmp_path)
    return p, Budget(p, cfg(**limits))


def test_money_is_held_before_a_call_and_the_real_cost_is_recorded_after(tmp_path):
    _, b = budget(tmp_path)
    hold = b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6", parts=2)
    assert hold.cap == 11.25 and hold.amount == 12.0 and b.held == 12.0
    b.settle(hold, 0.40)
    assert b.spent == 0.40 and b.held == 0


@pytest.mark.parametrize("cost", [None, 0, 0.0, -1, float("nan"), float("inf"), True, "3"])
def test_a_missing_or_odd_cost_is_charged_in_full(tmp_path, cost):
    _, b = budget(tmp_path)
    hold = b.set_aside("s", "checker", "claude-opus-5-6")
    assert b.settle(hold, cost) == hold.amount


def test_a_crash_leaves_a_call_open_and_the_restart_charges_all_of_it(tmp_path):
    p, b = budget(tmp_path)
    hold = b.set_aside("s", "checker", "claude-opus-5-6")
    restarted = Budget(Project(p.root), cfg())
    assert restarted.spent == hold.amount and restarted.held == 0


def test_a_model_with_no_known_price_is_refused(tmp_path):
    _, b = budget(tmp_path)
    with pytest.raises(ModelNotPriced):
        b.set_aside("s", "checker", "claude-mystery-9")


def test_a_ceiling_on_one_call_can_be_set(tmp_path):
    p = project(tmp_path)
    config = cfg()
    config["budget"]["call_ceiling_usd"] = 3.0
    b = Budget(p, config)
    assert b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6", parts=2).cap == 3.0


def test_many_small_holds_can_never_pass_the_total_or_dig_into_the_reserve(tmp_path):
    _, b = budget(tmp_path)
    holds = 0
    try:
        for _ in range(500):
            b.set_aside("s", "checker", "claude-opus-5-6")  # non-report calls
            holds += 1
    except BudgetExhausted:
        pass
    assert b.held + b.spent <= 50 - 5 + 1e-9  # the report reserve stays untouched
    assert holds > 0


def test_two_calls_at_the_same_moment_never_spend_the_same_money(tmp_path):
    _, b = budget(tmp_path, project_budget_usd=10, report_reserve_usd=1)
    got, errors = [], []

    def take():
        try:
            got.append(b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6", parts=1))
        except BudgetExhausted as e:
            errors.append(e)

    threads = [threading.Thread(target=take) for _ in range(12)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert sum(h.amount for h in got) <= 10 - 1 + 1e-9
    assert len(got) + len(errors) == 12 and errors


def test_unused_money_moves_forward_when_a_stage_closes(tmp_path):
    _, b = budget(tmp_path)
    h = b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6", parts=1)
    b.settle(h, 1.0)
    before = b.set_aside("s", "problem_pro", "claude-opus-5-6", parts=1).cap
    b.close_pot("competitor"); b.close_pot("customer")
    after = b.set_aside("s", "problem_pro", "claude-opus-5-6", parts=1).cap
    assert after > before


def test_a_warning_comes_once_at_the_warning_level(tmp_path):
    _, b = budget(tmp_path, budget_warning_usd=1)
    b.settle(b.set_aside("s", "checker", "claude-opus-5-6"), 1.5)
    assert b.warning_due() is True and b.warning_due() is False


def test_crashing_calls_in_every_pot_can_never_eat_the_report_reserve(tmp_path):
    _, b = budget(tmp_path)
    roles = ["competitor_researcher", "customer_researcher", "problem_pro", "solution_pro", "checker"]
    models = {r: ("claude-sonnet-5-6" if "researcher" in r else "claude-opus-5-6") for r in roles}
    with pytest.raises(BudgetExhausted):
        for i in range(500):
            role = roles[i % 5]
            b.settle(b.set_aside("s", role, models[role], parts=1), None)  # every call crashes: charged in full
    assert b.spent + b.held <= 50 - 5 + 1e-9
    assert b.set_aside("report", "checker", "claude-opus-5-6", for_report=True).cap >= 0.05


def test_reports_can_use_the_reserve_when_research_money_is_gone(tmp_path):
    _, b = budget(tmp_path, project_budget_usd=10, report_reserve_usd=2)
    with pytest.raises(BudgetExhausted):
        for _ in range(20):
            b.settle(b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6"), None)
    assert b.set_aside("report", "checker", "claude-opus-5-6", for_report=True).cap > 0


# ---- the owner's cost settings ------------------------------------------------
def test_the_shipped_settings_are_the_ones_the_owner_chose():
    from tests.helpers import shipped
    c = shipped()
    assert c["budget"]["call_ceiling_usd"] == {
        "competitor_researcher": 3.0, "hands_on_tester": 3.0, "customer_researcher": 3.0,
        "problem_pro": 4.0, "solution_pro": 4.0, "checker": 4.0}
    assert (c["limits"]["companies_max"], c["limits"]["search_rounds_per_pass"],
            c["limits"]["max_turns_per_call"], c["limits"]["max_minutes_per_call"]) == (1, 3, 60, 20)  # owner, 2026-12-26: 1 company, 60 turns, 20 minutes
    assert c["settings"]["default_new_project_budget_usd"] == 10 and c["settings"]["review_each_stage"] is True
    assert c["limits"]["project_budget_usd"] == 50  # the master cap is untouched


def test_each_role_has_its_own_ceiling_and_a_crash_costs_at_most_ceiling_plus_headroom(tmp_path):
    from tests.helpers import shipped
    p = project(tmp_path)
    b = Budget(p, shipped())
    r = b.set_aside("s", "competitor_researcher", "claude-sonnet-5-6", parts=2)
    c = b.set_aside("s", "problem_pro", "claude-sonnet-5-6", parts=1)
    assert (r.cap, r.amount) == (3.0, 3.75) and (c.cap, c.amount) == (4.0, 4.75)
    with pytest.raises(BudgetExhausted):  # the Checker is off: its pot is empty, so it can never be paid
        b.set_aside("s", "checker", "claude-sonnet-5-6", parts=1)
    assert b.settle(r, None) == 3.75  # a crash is charged in full, and that is now at most $3.75


def test_a_new_project_gets_a_scaled_cap_reserve_and_warning():
    from tests.helpers import shipped
    ten = C.scaled(shipped(), 10)
    assert (ten["limits"]["project_budget_usd"], ten["limits"]["report_reserve_usd"],
            ten["limits"]["budget_warning_usd"]) == (10, 1.0, 8.0)
    assert shipped()["limits"]["project_budget_usd"] == 50  # the original is untouched
    for bad in (0, -1, 50.01):
        with pytest.raises(C.ConfigError):
            C.scaled(shipped(), bad)


def test_a_ten_dollar_project_cannot_spend_more_than_ten(tmp_path):
    from tests.helpers import shipped
    b = Budget(project(tmp_path), C.scaled(shipped(), 10))
    roles = [("competitor_researcher", "claude-sonnet-5-6"), ("customer_researcher", "claude-sonnet-5-6"),
             ("problem_pro", "claude-sonnet-5-6"), ("solution_pro", "claude-sonnet-5-6"), ("customer_researcher", "claude-sonnet-5-6")]
    with pytest.raises(BudgetExhausted):
        for i in range(300):
            role, model = roles[i % 5]
            b.settle(b.set_aside("s", role, model, parts=1), None)  # worst case: every call fails
    assert b.spent + b.held <= 10 - 1 + 1e-9 and b.spent <= 10
