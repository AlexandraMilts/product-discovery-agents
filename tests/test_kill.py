"""Kill the run at every place it can be killed, restart it, and check the safety rules still hold."""
import os

import pytest

from discovery_team import changelog
from discovery_team.agents import PracticeAgents
from discovery_team.runner import Runner
from tests.helpers import Fault, ask_for_a_card, counters, drive, handson, make, read, shipped, spent


def reviewing():  # noqa
    return shipped()  # the owner's real settings: ceilings on, reviews on


def hands_on_agents():
    return PracticeAgents(behaviour={"competitor_researcher": ask_for_a_card("Practice Co", ("Practice Co", "Second Co"))})


def count_points(tmp_path, config, agents):
    fault = Fault()
    drive(make(tmp_path / "count", config=config()), agents(), fault_factory=lambda: fault)
    return fault.n


def my_points(total):
    chunk, chunks = (int(x) for x in os.environ.get("KILL_CHUNK", "0/1").split("/"))
    return [k for k in range(1, total + 1) if k % chunks == chunk]


def kill_everywhere(base, config, agents, cards):
    total = count_points(base, config, agents)
    assert total > 100  # there really are many places
    failures = []
    for k in my_points(total):
        root = make(base / f"k{k}", name="p", config=config())
        seen = {"spent": 0.0, "counters": {}}

        def after_kill():
            now_spent, now_counters = spent(root), counters(root)
            if now_spent + 1e-9 < seen["spent"] or any(now_counters.get(n, 0) < v for n, v in seen["counters"].items()):
                failures.append((k, "money or a counter went backwards"))
            seen.update(spent=now_spent, counters=now_counters)

        try:
            status, runner = drive(root, agents(), fault_factory=lambda k=k: Fault(k), on_restart=after_kill)
        except Exception as error:
            failures.append((k, f"{type(error).__name__}: {error}"))
            continue
        problems = []
        if status != "done":
            problems.append(f"status {status}: {read(root, 'state.json')['stop_reason']}")
        if spent(root) > 50:
            problems.append(f"spent {spent(root)}")
        rows = runner.project.read_jsonl("approvals.jsonl")
        if cards == 0 and rows:
            problems.append("an approval appeared from nowhere")
        if cards:
            asked = [r for r in rows if r["event"] == "card"]
            decided = [r for r in rows if r["event"] == "decision"]
            if len(asked) != 1 or len(decided) != 1 or decided[0]["answer"] != "yes" or any(r["event"] == "used" for r in rows):
                problems.append(f"the card trail is wrong: {len(asked)} cards, {len(decided)} answers")
        mismatch = changelog.mismatches(runner.project)
        if mismatch != ([], []):
            problems.append(f"change log mismatch {mismatch}")
        r = Runner(root, PracticeAgents())
        if r.evidence.audit():
            problems.append("evidence audit failed")
        r.evidence.close()
        if list(root.rglob("*.tmp~")):
            problems.append("half-written file left behind")
        if problems:
            failures.append((k, "; ".join(problems)))
    assert not failures, failures[:10]


def test_kill_at_every_point(tmp_path_factory):
    kill_everywhere(tmp_path_factory.mktemp("kill"), reviewing, PracticeAgents, cards=0)


def test_kill_at_every_point_with_hands_on_testing_and_a_card_to_answer(tmp_path_factory):
    def config():
        c = handson()
        c["settings"]["review_each_stage"] = True
        return c
    kill_everywhere(tmp_path_factory.mktemp("kill2"), config, hands_on_agents, cards=1)
