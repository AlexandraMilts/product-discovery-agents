import copy
import json
from pathlib import Path

from discovery_team import config as C
from discovery_team.agents import AgentResult, PracticeAgents
from discovery_team.runner import Killed, Runner


def shipped():
    """The settings exactly as the owner has them in config.toml, with the review pauses on."""
    return copy.deepcopy(C.load())


def cfg(**limits):
    """The prompt's original limits and no per-call ceiling, so the money tests have round numbers."""
    config = copy.deepcopy(C.load())
    config["limits"].update(companies_max=10, search_rounds_per_pass=6, max_turns_per_call=60,
                            max_minutes_per_call=30)
    config["budget"]["call_ceiling_usd"] = 0
    config["settings"]["split_by_company"] = False  # the single-call design stays tested; split tests turn it on
    config["settings"]["checker_enabled"] = True  # the prompt's original design, so the Checker logic stays tested
    config["budget"]["split"] = {"competitor": 0.45, "customer": 0.15, "problem_pro": 0.10, "solution_pro": 0.10,
                                 "checker": 0.10}
    config["limits"].update(limits)
    config["settings"]["review_each_stage"] = False  # tests that need the pauses switch them on themselves
    return config


def make(tmp_path, name="t1", config=None, **kw):
    return Runner.create(Path(tmp_path), name, "Is there room for a new tool?", config or cfg(), **kw)


def read(root, relative, default=None):
    path = Path(root) / relative
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def spent(root):
    data = read(root, "budget.json", {"calls": []})
    return sum(c["cost"] for c in data["calls"] if c["status"] == "done")


def counters(root):
    return read(root, "counters.json", {})


class Fault:
    """Counts every place a crash could happen, and raises Killed at a chosen one."""

    def __init__(self, kill_at=None):
        self.n, self.kill_at, self.points = 0, kill_at, []

    def __call__(self, point):
        self.points.append(point)
        self.n += 1
        if self.kill_at is not None and self.n == self.kill_at:
            raise Killed(point)


def drive(root, agents=None, fault_factory=None, owner="approve", max_loops=40, on_restart=None):
    """Run to the end like an owner would: answer the questions, restart after every kill."""
    agents = agents or PracticeAgents()
    kills, status = 0, None
    for _ in range(max_loops):
        runner = None
        try:
            runner = Runner(root, agents, fault=fault_factory() if fault_factory else None)
            status = runner.run()
            while status == "waiting_owner" and runner.state["pending"]:
                item = runner.state["pending"][0]
                runner.answer(0, "yes" if item["kind"] in ("network", "card") else owner)
                if owner != "approve" and item["kind"] == "stop":
                    break
                status = runner.run()
        except Killed:
            kills += 1
            fault_factory = None  # kill once, then let the restart run clean
            if on_restart:
                on_restart()
            continue
        finally:
            if runner is not None:
                runner.evidence.close()
        if status in ("done", "ended", "stopped_limit", "stopped"):
            return status, runner
    raise AssertionError("never finished")


def splitting(**limits):
    from tests.helpers import shipped
    config = shipped()
    config["settings"]["review_each_stage"] = False
    config["limits"]["companies_max"] = 4  # these tests are about the split, not about the owner's current company limit
    config["limits"].update(limits)
    return config


def handson(**limits):
    config = splitting(**limits)
    config["settings"]["hands_on_enabled"] = True
    return config


def ask_for_a_card(company="A Co", companies=("A Co", "B Co")):
    """A practice 'researcher' that queues one sign-up card, the way the real request_access tool will."""
    def behave(spec):
        if spec.step == "access_plan":
            from discovery_team.approvals import Approvals, Card
            snap = spec.evidence.save_snapshot("https://practice.invalid/terms", "You may use the service for your own business.",
                                               "product_site")
            Approvals(spec.project, spec.counters, spec.evidence, 24).request(Card(
                company=company, kind="sign_up", what="Create a trial", why="See onboarding", gaps=["onboarding"],
                actions=["submit_signup"], domains=["practice.invalid"], fields={"email": "desk@mail.example"},
                uses_persona=True, needs_payment_details=False, terms_snapshot=snap,
                terms_excerpt="You may use the service for your own business.", terms_bans=[], trial_length="14 days",
                at_end="Closes. No payment."))
            return AgentResult({"requested": 1}, 0.1)
        return AgentResult(PracticeAgents(behaviour={"scout_companies": list(companies)})._answer(spec), 0.1)
    return behave
