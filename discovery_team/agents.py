"""How the runner talks to agents. Phase 1 has only practice agents: no AI, no cost."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class CallSpec:
    role: str
    step: str
    model: str
    cap_usd: float          # the call's own money limit
    max_turns: int
    timeout_s: float
    input: dict
    evidence: object        # the evidence store (the tools use it; the runner never trusts what they return)
    brief: str = ""         # the owner's brief (question, decision, scope), as text
    project: object = None  # the project folder (real agents save screenshots and logs there)
    counters: object = None  # the saved limits (page limits, repeat guard) that the browser tools use
    cancelled: threading.Event = field(default_factory=threading.Event)


@dataclass
class AgentResult:
    output: dict
    cost_usd: float | None
    stop_reason: str = "done"


class PracticeAgents:
    """Plays every role with fixed answers. 'behaviour' lets tests make an agent misbehave."""

    def __init__(self, cost: float = 0.25, behaviour: dict | None = None):
        self.cost = cost
        self.behaviour = behaviour or {}
        self.calls: list[tuple[str, str]] = []

    def run(self, spec: CallSpec) -> AgentResult:
        self.calls.append((spec.role, spec.step))
        mode = self.behaviour.get(spec.role) or self.behaviour.get(spec.step)
        if callable(mode):
            return mode(spec)
        if mode == "crash":
            raise RuntimeError("practice agent crashed")
        if mode == "no_cost":
            return AgentResult(self._answer(spec), None)
        if mode == "zero_cost":
            return AgentResult(self._answer(spec), 0.0)
        if mode == "slow":
            for _ in range(200):
                if spec.cancelled.is_set():
                    break
                time.sleep(0.05)
            return AgentResult(self._answer(spec), self.cost)
        return AgentResult(self._answer(spec), self.cost)

    # ---- fixed answers ----------------------------------------------------
    def _answer(self, spec: CallSpec) -> dict:
        role, step, ev = spec.role, spec.step, spec.evidence
        if step == "access_plan":
            return {"requested": 0}
        if step.startswith("report_"):
            return {"text": f"Practice report: {step.removeprefix('report_')}."}
        if role == "hands_on_tester":
            return {"steps": [{"task": "sign up", "result": "practice only"}], "new_facts": 0, "fact_ids": [], "gaps": []}
        if role in ("competitor_researcher", "customer_researcher"):
            subject = "Practice Co" if role == "competitor_researcher" else "Practice problem"
            page = f"Practice page for {role} {spec.step}. The plan costs 12 dollars a month. Setup takes 3 steps."
            snap = ev.save_snapshot(f"https://practice.invalid/{role}/{step}/{spec.input.get('company', '')}", page,
                                    "pricing" if role == "competitor_researcher" else "forum")
            kind = "vendor_claim" if role == "competitor_researcher" else "user_report"
            fact = ev.save_fact(kind=kind, statement="The plan costs 12 dollars a month.", subject=subject,
                                snapshot=snap, excerpt="The plan costs 12 dollars a month.",
                                published="2026-06-01", agent=role, pass_no=spec.input.get("pass", 1))
            new = 0 if spec.input.get("no_new_facts") else 1
            if step.endswith("_scout"):
                return {"companies": list(self.behaviour.get("scout_companies", ["Practice Co", "Second Co"])),
                        "new_facts": 0, "fact_ids": [], "gaps": ["scout gap"]}
            return {"companies": spec.input.get("companies", ["Practice Co"] * 12),
                    "candidates": [f"problem {i}" for i in range(spec.input.get("candidates", 4))],
                    "new_facts": new, "fact_ids": [fact], "gaps": ["no live demo"]}
        if role == "problem_pro" and step == "pp_feedback":
            return {"feedback": [{"item": f"cell {i}", "problem": "insufficient", "needed": "a second source",
                                  "blocks": "the price comparison"} for i in range(12)]}
        if role == "problem_pro" and step == "pp_verdict":
            return {"verdict": self.behaviour.get("verdict", "accept_with_gaps"), "open": ["live demo"]}
        if role == "problem_pro":
            return {"problems": [f"problem {i}" for i in range(8)]}
        if role == "solution_pro" and step == "solution_check":
            more = self.behaviour.get("never_satisfied", False)
            return {"feedback": [{"item": "problem 1", "problem": "unclear", "needed": "who has it",
                                  "blocks": "drafting"}] if more else []}
        if role == "solution_pro":
            return {"options": [{"problem": f"problem {i}", "text": "option"} for i in range(3)]}
        if role == "checker":
            return {"issues": list(self.behaviour.get("checker_issues", [])), "marks": {}}
        return {}
