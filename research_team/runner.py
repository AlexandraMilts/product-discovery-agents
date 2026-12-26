"""The runner: a state machine that saves its state after every step. Agents never call each other."""
from __future__ import annotations

import concurrent.futures as futures
import hashlib
import json
import re
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from . import auth, changelog, config as config_mod
from .agents import AgentResult, CallSpec
from .approvals import Approvals
from .budget import Budget, BudgetExhausted, ModelNotPriced
from .evidence import Evidence
from .limits import Counters, LimitReached
from .store import FOLDERS, Project, ProjectLock

STEPS = ["brief", "start_check", "pass1", "pp_feedback", "pass2", "pp_verdict", "access_plan", "hands_on", "checker_1", "stop_1",
         "problem_list", "solution_check", "checker_2", "stop_2", "solutions", "checker_3", "stop_3",
         "close_down"]
# After these steps the run pauses so the owner can look at the work before the next step spends money.
REVIEWS = {
    "brief": ["brief.md"],
    "pass1": ["work/competitor_researcher_pass1.json", "work/customer_researcher_pass1.json", "work/gaps.json"],
    "pp_feedback": ["work/pp_feedback.json"],
    "pass2": ["work/competitor_researcher_pass2.json", "work/customer_researcher_pass2.json", "work/gaps.json"],
    "pp_verdict": ["work/verdict.json", "work/gaps.json"],
    "access_plan": ["approvals.jsonl"],
    "hands_on": ["work/hands_on.json", "trial_accounts.jsonl"],
    "problem_list": ["work/problems.json"],
    "solution_check": ["work/sp_feedback.json", "work/gaps.json"],
    "solutions": ["work/solutions.json"],
}
STOPS = {"stop_1": ("competitors", "customers"), "stop_2": ("problems",), "stop_3": ("solutions",)}
# How many calls each pot expects to pay for, so one call can't take it all.
PLANNED = {"competitor": 2, "customer": 2, "problem_pro": 4, "solution_pro": 4, "checker": 6}
PROCESS_WORDS = re.compile(r"\b(method|methodology|process|approach|how (the )?research|should have searched|"
                           r"your search|reasoning|why did you)\b", re.I)
RANKING_KEYS = {"rank", "ranking", "recommend", "recommended", "recommendation", "priority", "score"}


class FeedbackItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: str
    problem: str  # one of the five
    needed: str
    blocks: str


FEEDBACK_PROBLEMS = {"useless", "unclear", "conflicting", "confusing", "insufficient"}


class Killed(BaseException):
    """Used by tests to stop the run at an exact point, like a power cut. Never caught."""


class StopRequested(Exception):
    pass


class Runner:
    def __init__(self, root: Path, agents, clock=None, fault=None):
        kwargs = {"fault": fault}
        if clock:
            kwargs["clock"] = clock
        self.project = Project(root, **kwargs)
        self.agents = agents
        self.config = self.project.read_json("config.json")
        self.counters = Counters(self.project, self.config["limits"])
        self.budget = Budget(self.project, self.config)
        self.evidence = Evidence(self.project)
        self.approvals = Approvals(self.project, self.counters, self.evidence,
                                   self.config["settings"]["approval_hours"])
        self.state = self.project.read_json("state.json")
        changelog.note_owner_files(self.project)

    # ---- creating a project ----------------------------------------------
    @staticmethod
    def create(base: Path, name: str, question: str, cfg: dict, decision: str = "", scope: str = "",
               competes: bool = False, day_rate: str = "", clock=None, fault=None, brief_text: str = "") -> Path:
        from .store import check_name
        root = Path(base).resolve() / "projects" / check_name(name)
        if root.exists():
            raise FileExistsError(f"A project called '{name}' already exists.")
        kwargs = {"fault": fault}
        if clock:
            kwargs["clock"] = clock
        project = Project(root, **kwargs)
        root.mkdir(parents=True)
        for folder in FOLDERS:
            (root / folder).mkdir()
        project.write_json("config.json", cfg)
        project.write_json("state.json", {
            "name": name, "step": 0, "status": "new", "pending": [], "stop_reason": "", "work": {},
            "inputs": {"question": question, "decision": decision, "scope": scope, "competes": competes,
                       "day_rate": day_rate, "brief_given": bool(brief_text.strip())}, "created": project.stamp()})
        if brief_text.strip():  # the owner's whole brief, used as written from the very start
            project.write_text("brief.md", brief_text if brief_text.endswith("\n") else brief_text + "\n")
        project.write_json("budget.json", {"calls": [], "closed_pots": [], "warned": False})
        project.write_json("counters.json", {})
        changelog.take_before_picture(project)
        project.record("project_created", name=name)
        return root

    # ---- running ----------------------------------------------------------
    def run(self) -> str:
        """Carry on from the saved step until a stop, a limit, or the end. Returns the status."""
        with ProjectLock(self.project):
            self.project.clear_temp()
            self.project.delete("stop.flag")
            if self.state["status"] in ("done", "ended"):
                return self.state["status"]
            if self.state["status"] == "stopped_limit":
                self.state["stop_reason"] = ""
            self._set(status="running")
            try:
                while self.state["step"] < len(STEPS):
                    if self.project.exists("stop.flag"):
                        raise StopRequested()
                    name = STEPS[self.state["step"]]
                    if any(p["kind"] == "review" for p in self.state["pending"]):
                        return self._finish("waiting_owner")
                    if name in STOPS and self._waiting_at(name):
                        return self._finish("waiting_owner")
                    advance = getattr(self, "step_" + name)()
                    if advance is False:  # the step is waiting for the owner
                        return self._finish("waiting_owner")
                    self._set(step=self.state["step"] + 1)
                    self.project.fault("step done " + name)
                    self._ask_for_review(name)
                return self._finish("done")
            except StopRequested:
                self.project.log("Stopped on request.")
                return self._finish("stopped", "You asked to stop. Use 'resume' to carry on.")
            except (LimitReached, BudgetExhausted) as error:
                return self._finish("stopped_limit", self._limit_text(error))
            except ModelNotPriced as error:
                return self._finish("stopped_limit", str(error))

    def _ask_for_review(self, name: str) -> None:
        if name in ("access_plan", "hands_on") and not self._hands_on():
            return
        if not self.config["settings"].get("review_each_stage") or name not in REVIEWS:
            return
        if name in self.state.get("reviewed", []):
            return
        files = [f for f in REVIEWS[name] if self.project.exists(f)]
        self.state["pending"].append({
            "kind": "review", "name": name, "read": files,
            "question": f"Stage '{name}' is done. Look at it, then approve to go on, or end the project."})
        self._set(pending=self.state["pending"])

    def _finish(self, status: str, reason: str = "") -> str:
        self._set(status=status, stop_reason=reason)
        self.evidence.export_csv()
        changelog.build(self.project)
        return status

    def _limit_text(self, error) -> str:
        step = STEPS[self.state["step"]] if self.state["step"] < len(STEPS) else "end"
        return (f"Stopped at step '{step}': {error}. Missing because of this: the rest of that step and "
                f"every step after it. Nothing was retried. Only you can allow more (research allow-more).")

    def _set(self, **changes) -> None:
        self.state.update(changes)
        self.project.write_json("state.json", self.state)

    def _waiting_at(self, name: str) -> bool:
        return any(p["kind"] == "stop" and p["name"] == name for p in self.state["pending"])

    # ---- one agent call ---------------------------------------------------
    def call(self, role: str, step: str, payload: dict, for_report: bool = False) -> AgentResult:
        if self.project.exists("stop.flag"):
            raise StopRequested()
        key = hashlib.sha256(json.dumps([role, step, payload], sort_keys=True, default=str).encode()).hexdigest()[:16]
        self.counters.use("same_action_repeat_max", key)  # the same call 4 times is blocked
        if getattr(self.agents, "needs_browser", False):  # no paid call unless the free browser check just passed
            from . import precheck
            why = precheck.stale_reason(self.project.root.parents[1], float(config_mod.load()["settings"].get("browser_check_minutes", 60)))
            if why:
                raise LimitReached("browser_check", why)
        if getattr(self.agents, "needs_key", False):
            try:
                auth.sdk_env(config_mod.load())  # no key: refuse now, before any money is set aside
            except auth.AuthProblem as error:
                raise LimitReached("api_key", str(error))
        pot = config_mod.ROLE_POT[role]
        used = sum(1 for c in self.budget.data["calls"] if c["pot"] == pot)
        hold = self.budget.set_aside(step, role, self.config["models"][role],
                                     parts=max(1, self._planned(pot) - used), for_report=for_report)
        self.project.fault("after set aside")
        spec = CallSpec(role=role, step=step, model=self.config["models"][role], cap_usd=hold.cap,
                        max_turns=int(self.config["limits"]["max_turns_per_call"]),
                        timeout_s=float(self.config["limits"]["max_minutes_per_call"]) * 60,
                        input=payload, evidence=self.evidence,
                        brief=self.project.path("brief.md").read_text(encoding="utf-8") if self.project.exists("brief.md") else "",
                        project=self.project, counters=self.counters)
        pool = futures.ThreadPoolExecutor(max_workers=1)
        stop_for = None
        started = self.project.stamp()
        try:
            result = pool.submit(self.agents.run, spec).result(timeout=spec.timeout_s)
            cost, note = result.cost_usd, f"{role} {step}"
        except futures.TimeoutError:
            spec.cancelled.set()
            result, cost, note = None, None, "Timed out."
        except (auth.AuthProblem, auth.ToolsMissing) as error:
            # Stopped on the call's very first message, before the model did any work: charge a token amount, not the whole hold.
            result, cost, note, stop_for = None, 0.01, f"Stopped at once: {type(error).__name__}.", error
        except Exception as error:  # a crashed call still counts as spent, in full
            result, cost, note = None, None, f"Crashed: {type(error).__name__}"
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        charged = self.budget.settle(hold, cost, note)
        self.project.append_jsonl("attempts.jsonl", {
            "at": started, "role": role, "step": step, "model": spec.model, "ok": result is not None,
            "note": note, "charged_usd": charged})
        self.project.log(f"{role} / {step}: charged ${charged:.2f}. Total spent ${self.budget.spent:.2f}.")
        if self.budget.warning_due():
            self.project.log(f"WARNING: ${self.budget.warning:.0f} of ${self.budget.total:.0f} is spent.")
            self.state["warnings"] = self.state.get("warnings", []) + [self.project.stamp()]
        if stop_for is not None:
            raise LimitReached("tools" if isinstance(stop_for, auth.ToolsMissing) else "api_key", str(stop_for))
        failed = result is None or bool(result.output.get("failed"))
        if result is not None and failed and role in ("problem_pro", "solution_pro"):
            self._gaps(f"{role} / {step} failed ({result.output.get('reason', 'no reason given')}). "
                       f"It was charged what it cost, and nothing was changed.")
        streak = self.state.get("fail_streak", 0) + 1 if failed else 0
        self._set(fail_streak=streak)
        if streak >= int(self.config["limits"].get("consecutive_failures_max", 2)):
            raise LimitReached("consecutive_failures_max", f"{streak} calls failed in a row; each was charged in full")
        if result is None:
            return AgentResult({"failed": True, "reason": note}, charged, "failed")
        return result

    # ---- helpers ----------------------------------------------------------
    def _split(self) -> bool:
        return bool(self.config["settings"].get("split_by_company", False))

    def _hands_on(self) -> bool:
        return bool(self.config["settings"].get("hands_on_enabled", False))

    def _planned(self, pot: str) -> int:
        """How many calls the pot is shared between. Split by company: 1 scout, then every company in both passes."""
        if pot == "competitor" and self._split():
            hands_on = int(self.config["limits"]["companies_max"]) if self._hands_on() else 0
            return 2 * int(self.config["limits"]["companies_max"]) + 1 + (1 if self._hands_on() else 0) + hands_on
        return PLANNED[pot]

    def _work(self, name: str, value=None):
        if value is None:
            return self.project.read_json(f"work/{name}.json", {})
        self.project.write_json(f"work/{name}.json", value)
        return value

    def _feedback(self, items: list[dict], seen_key: str) -> tuple[list[dict], list[str]]:
        """Keep valid items only, most important first. A point can be raised once."""
        seen = set(self._work("seen_feedback").get(seen_key, []))
        kept, dropped = [], []
        for raw in items:
            try:
                item = FeedbackItem(**raw)
            except (ValidationError, TypeError):
                dropped.append("badly formed")
                continue
            if item.problem not in FEEDBACK_PROBLEMS:
                dropped.append(f"unknown kind '{item.problem}'")
            elif PROCESS_WORDS.search(" ".join((item.item, item.needed, item.blocks))):
                dropped.append("it criticised the method, not the result")
            elif item.item in seen:
                dropped.append("already raised once")
            elif len(kept) >= int(self.config["limits"]["feedback_items_per_round"]):
                dropped.append("over the limit for one round")
            else:
                kept.append(item.model_dump())
        everything = self._work("seen_feedback")
        everything[seen_key] = sorted(seen | {k["item"] for k in kept})
        self._work("seen_feedback", everything)
        return kept, dropped

    def _gaps(self, *more: str) -> None:
        gaps = self._work("gaps") or {"list": []}
        for gap in more:
            if gap not in gaps["list"]:
                gaps["list"].append(gap)
        self._work("gaps", gaps)

    def _budget_gap(self, what: str) -> None:
        self._gaps(f"{what} was not done: the money set aside for it ran out.")
        self.state["out_of_money"] = True

    # ---- steps ------------------------------------------------------------
    def step_brief(self):
        inputs = self.state["inputs"]
        if inputs.get("brief_given") and self.project.exists("brief.md"):
            return  # the owner's own brief file is used exactly as written
        self.project.write_text("brief.md", "\n".join([
            "# Brief", "", f"**Question:** {inputs['question']}", f"**Decision it feeds:** {inputs['decision'] or 'not stated'}",
            f"**In and out of scope:** {inputs['scope'] or 'not stated'}",
            f"**Owner competes with these companies:** {'yes' if inputs['competes'] else 'no'}",
            f"**Team day rate and currency:** {inputs['day_rate'] or 'not given (effort only)'}", ""]))

    def step_start_check(self):
        if not self.state.get("network_ok"):
            if not any(p["kind"] == "network" for p in self.state["pending"]):
                self.state["pending"].append({"kind": "network", "question":
                                              "Are you on your own network (not a work, school or public one)? (yes / no)"})
            return False
        self._work("start_check", {"sources": "practice agents: not tested against real sources"})

    def _keep_companies(self, names: list[str], number: int) -> list[str]:
        names = list(dict.fromkeys(names))
        kept = names[: int(self.config["limits"]["companies_max"])]
        for company in kept:
            try:
                self.counters.use_once("passes_per_company", company.casefold(), f"pass{number}")
            except LimitReached:
                self._gaps(f"{company}: no more passes allowed.")
        if len(names) > len(kept):
            self._gaps(f"{len(names) - len(kept)} more companies were found. The {len(kept)} most relevant "
                       f"to the question were kept (the agent's own order).")
        return kept

    def _competitor_split(self, number: int, extra: dict) -> None:
        """One small call per company. A failed call costs one company, never the whole pass."""
        role = "competitor_researcher"
        if number == 1 and not self._work("competitor_scout"):
            try:
                scout = self.call(role, "pass1_scout", {"pass": 1, **extra}).output
            except BudgetExhausted:
                return self._budget_gap("Finding the companies")
            if scout.get("failed"):
                return self._gaps(f"Finding the companies failed ({scout['reason']}).")
            self._gaps(*scout.get("gaps", []))
            self._work("companies", {"list": self._keep_companies(list(scout.get("companies", [])), 1)})
            self._work("competitor_scout", {"done": True})
            self.project.fault("after scout")
        companies = self._work("companies").get("list", [])
        if number == 2:
            for company in companies:
                try:
                    self.counters.use_once("passes_per_company", company.casefold(), "pass2")
                except LimitReached:
                    self._gaps(f"{company}: no more passes allowed.")
        done = []
        for index, company in enumerate(companies):
            name = f"competitor_researcher_pass{number}_{index:02d}"
            saved = self._work(name)
            if saved:
                done.append(saved)
                continue
            if self.state.get("out_of_money"):
                self._gaps(f"{company} was not researched in pass {number}: the money set aside ran out.")
                continue
            try:
                out = self.call(role, f"pass{number}_company", {"pass": number, "company": company, **extra}).output
            except BudgetExhausted:
                self._budget_gap(f"Pass {number} for {company}")
                continue
            if out.get("failed"):
                self._gaps(f"{company}: pass {number} failed ({out['reason']}).")
                continue
            if out.get("new_facts", 0) == 0:
                self._gaps(f"{company}: pass {number} added no new useful fact.")
            self._gaps(*out.get("gaps", []))
            self._work(name, out)
            self._record_in_product(company, out.get("in_product_why", ""))
            done.append(out)
            self.project.fault(f"after {company} pass{number}")
        if companies and not self.state.get("out_of_money") or done:
            self._work(f"{role}_pass{number}", {"companies": companies, "new_facts": sum(o.get("new_facts", 0) for o in done),
                                               "fact_ids": [f for o in done for f in o.get("fact_ids", [])],
                                               "researched": len(done)})

    def _record_in_product(self, company: str, why: str) -> None:
        """What was seen in the product itself for this company: a tour, a trial, or neither. Decided by code from the
        saved pages. The reason is the researcher's own words."""
        from .browser import BrowserSession
        slug = BrowserSession.slug(company)
        surfaces = {r["surface"] for r in self.project.read_jsonl("in_product.jsonl") if BrowserSession.slug(r["company"]) == slug}
        seen = "trial" if "trial" in surfaces else "tour" if "tour" in surfaces else "neither"
        table = self._work("in_product") or {}
        old = table.get(company, {})
        table[company] = {"seen": seen, "why": why.strip() or old.get("why") or "the researcher gave no reason"}
        self._work("in_product", table)

    def _pass(self, number: int, extra: dict):
        companies_seen = self._work("companies").get("list", [])
        for role in ("competitor_researcher", "customer_researcher"):
            if self.state.get("out_of_money") and not (role == "competitor_researcher" and self._split()):
                break
            if self._work(f"{role}_pass{number}"):
                continue  # finished before a restart
            if role == "competitor_researcher" and self._split():
                self._competitor_split(number, extra)
                self.project.fault(f"after {role} pass{number}")
                continue
            try:
                result = self.call(role, f"pass{number}", {"pass": number, **extra})
            except BudgetExhausted:
                self._budget_gap(f"Pass {number} of the {role.split('_')[0]} research")
                continue
            out = result.output
            if out.get("failed"):
                self._gaps(f"Pass {number} of the {role.split('_')[0]} research failed ({out['reason']}).")
                continue
            if role == "competitor_researcher":
                names = list(dict.fromkeys(out.get("companies", [])))
                kept = names[: int(self.config["limits"]["companies_max"])]
                for company in kept:
                    try:
                        self.counters.use_once("passes_per_company", company.casefold(), f"pass{number}")
                    except LimitReached:
                        self._gaps(f"{company}: no more passes allowed.")
                if len(names) > len(kept):
                    self._gaps(f"{len(names) - len(kept)} more companies were found. The {len(kept)} most relevant "
                               f"to the question were kept (the agent's own order).")
                companies_seen = kept
                self._work("companies", {"list": kept})
            else:
                n = len(out.get("candidates", []))
                cap = int(self.config["limits"]["problem_candidates_max"])
                self._work("candidates", {"list": out.get("candidates", [])[:cap], "found": n})
                self.counters.use_once("customer_passes", "", f"pass{number}")
            if out.get("new_facts", 0) == 0:
                self._gaps(f"{role} pass {number} added no new useful fact, so it ended early.")
            self._gaps(*out.get("gaps", []))
            self._work(f"{role}_pass{number}", out)
            self.project.fault(f"after {role} pass{number}")

    def step_pass1(self):
        self._pass(1, {})

    def step_pp_feedback(self):
        if self.state.get("out_of_money") or self._work("pp_feedback"):
            return
        self.counters.use_once("problem_pro_feedback_rounds", "", "round")
        try:
            result = self.call("problem_pro", "pp_feedback", {"gaps": self._work("gaps")})
        except BudgetExhausted:
            return self._budget_gap("Problem PRO feedback")
        kept, dropped = self._feedback(result.output.get("feedback", []), "problem_pro")
        self._work("pp_feedback", {"items": kept, "dropped": dropped})

    def step_pass2(self):
        self._pass(2, {"feedback": self._work("pp_feedback").get("items", []),
                       "owner_comment": self._work("owner_comment").get("stop_1", "")})

    def step_pp_verdict(self):
        verdict, open_items = "accept_with_gaps", ["the verdict could not be asked for"]
        if not self.state.get("out_of_money"):
            try:
                out = self.call("problem_pro", "pp_verdict", {"gaps": self._work("gaps")}).output
                verdict = out.get("verdict")
                open_items = out.get("open", [])
            except BudgetExhausted:
                self._budget_gap("The Problem PRO verdict")
        if verdict not in ("accept", "accept_with_gaps"):  # there is no third pass
            open_items = open_items or [f"the PRO was not satisfied ('{verdict}')"]
            self._gaps(*[f"Left open after the last pass: {i}" for i in open_items])
            verdict = "accept_with_gaps"
        self._work("verdict", {"verdict": verdict, "open": open_items})
        self.budget.close_pot("competitor")
        self.budget.close_pot("customer")

    def _report(self, name: str, text: str) -> None:
        limit = int(self.config["settings"]["report_words_max"])
        words = text.split()
        body, overflow = (text, "") if len(words) <= limit else (" ".join(words[:limit]), " ".join(words[limit:]))
        if overflow:
            self.project.write_text(f"reports/{name}_detail.md", f"# {name}: detail that did not fit\n\n{overflow}\n")
            body += f"\n\n(The rest is in reports/{name}_detail.md.)"
        warning = self._work("warnings").get(name)
        if not self.config["settings"].get("checker_enabled", True):
            body = "> NOT MACHINE-CHECKED: the Checker is switched off. The owner reviews this report.\n\n" + body
        elif warning:
            body = f"> WARNING: this report went out with problems the Checker found: {warning}\n\n" + body
        self.project.write_text(f"reports/{name}.md", body + "\n")

    def _check(self, names: tuple[str, ...], producer: str):
        """Checker, then one fix round. Problems that remain are shown with a warning.
        With the Checker switched off (the owner's choice) no call is made and the owner is the check."""
        if not self.config["settings"].get("checker_enabled", True):
            for name in names:
                self._report(name, self._work("report_text").get(name, f"Practice report: {name}."))
            return
        try:
            issues = self.call("checker", "checker", {"reports": names}, for_report=True).output.get("issues", [])
            if issues:
                self.counters.use_once("checker_fix_rounds", ",".join(names), "fix")
                self.call(producer, "fix", {"issues": issues}, for_report=True)
                issues = self.call("checker", "checker_recheck", {"reports": names}, for_report=True) \
                    .output.get("issues", [])
        except (BudgetExhausted, LimitReached) as error:
            issues = [f"The check could not be finished: {error}"]
        warnings = self._work("warnings")
        for name in names:
            if issues:
                warnings[name] = "; ".join(map(str, issues))
        self._work("warnings", warnings)  # saved first, so the report can never go out without its warning
        for name in names:
            self._report(name, self._work("report_text").get(name, f"Practice report: {name}."))

    def step_access_plan(self):
        """The competitor researcher asks for the access it needs. Each ask becomes a card that only the owner answers."""
        if not self._hands_on():
            return
        if not self._work("access_plan"):
            try:
                self.call("competitor_researcher", "access_plan", {"gaps": self._work("gaps"),
                                                                    "companies": self._work("companies").get("list", [])})
            except BudgetExhausted:
                self._budget_gap("Planning access")
            self._work("access_plan", {"done": True})
            self.project.fault("after access plan")
        for entry in self.approvals.waiting():
            if not any(p["kind"] == "card" and p["id"] == entry["id"] for p in self.state["pending"]):
                card = entry["card"]
                self.state["pending"].append({
                    "kind": "card", "id": entry["id"], "company": card["company"], "card_kind": card["kind"],
                    "question": f"{card['company']}: {card['what']} ({card['kind']}). Answer yes, no, or override "
                                f"(only if the terms ban it).", "card": card})
        self._set(pending=self.state["pending"])
        if any(p["kind"] == "card" for p in self.state["pending"]):
            return False

    def step_hands_on(self):
        """Hands-on testing, one small call per company that the owner approved."""
        if not self._hands_on():
            return
        approved = self.approvals.approved_companies()
        companies = [c for c in self._work("companies").get("list", []) if " ".join(c.casefold().split()) in approved]
        results = self._work("hands_on") or {"companies": {}}
        for company in companies:
            if company in results["companies"] or self.state.get("out_of_money"):
                continue
            try:
                out = self.call("hands_on_tester", "hands_on", {"company": company}).output
            except BudgetExhausted:
                self._budget_gap(f"Hands-on testing of {company}")
                continue
            if out.get("failed"):
                self._gaps(f"{company}: hands-on testing failed ({out['reason']}).")
                continue
            self._gaps(*out.get("gaps", []))
            results["companies"][company] = {"steps": out.get("steps", []), "new_facts": out.get("new_facts", 0)}
            self._work("hands_on", results)
            self.project.fault(f"after hands-on {company}")
        for company in [c for c in self._work("companies").get("list", []) if c not in companies]:
            self._gaps(f"{company}: no hands-on test (no approval from the owner).")
        self._work("hands_on", results)

    def _material(self, name: str) -> dict:
        """What a report writer is given besides the saved facts."""
        gaps = self._work("gaps").get("list", [])
        if name == "competitors":
            return {"companies": self._work("companies").get("list", []), "gaps": gaps,
                    "seen_in_the_product_itself": self._work("in_product"),
                    "hands_on": self._work("hands_on").get("companies", {}), "verdict": self._work("verdict")}
        if name == "customers":
            return {"problem_candidates": self._work("candidates").get("list", []), "gaps": gaps}
        if name == "problems":
            return {"problems": self._work("problems").get("list", []), "gaps": gaps,
                    "note": "'solid' was worked out by code from the saved evidence; people are counted as separate saved "
                            "reports because usernames are never stored"}
        return {"options": self._work("solutions").get("options", []), "problems": self._work("problems").get("list", []),
                "gaps": gaps, "day_rate": self.state["inputs"].get("day_rate") or "not given: effort only"}

    def _link_facts(self, text: str) -> str:
        """Turn every [F0003] into a link to the page it came from, so every fact has an ID and a link."""
        def link(match):
            fact = self.evidence.fact(match.group(1))
            return f"[{match.group(1)}]({fact['address']})" if fact else match.group(0)
        return re.sub(r"\[?\b(F\d{4})\b\]?", link, text)

    def _write_reports(self, names: tuple[str, ...], role: str) -> None:
        texts = self._work("report_text") or {}
        for name in names:
            try:
                out = self.call(role, f"report_{name}", {"name": name, "material": self._material(name)}, for_report=True).output
                text = out.get("text")
                if out.get("failed") or not text:
                    raise LimitReached("report", f"the writer failed ({out.get('reason', 'no text')})")
                texts[name] = self._link_facts(text)
            except (BudgetExhausted, LimitReached) as error:
                texts[name] = (f"The {name} report could not be written: {error}. The saved evidence is in evidence.csv "
                               f"and the gaps are in work/gaps.json.")
                self._gaps(f"The {name} report could not be written ({error}).")
            self._work("report_text", texts)
            self.project.fault(f"after report {name}")

    def step_checker_1(self):
        self._write_reports(("competitors", "customers"), "problem_pro")
        self._check(("competitors", "customers"), "competitor_researcher")

    def _stop(self, name: str):
        if not any(p["kind"] == "stop" and p["name"] == name for p in self.state["pending"]):
            self.state["pending"].append({"kind": "stop", "name": name, "reports": list(STOPS[name]),
                                          "question": "Approve, send back with a comment, or end the project?"})
        return False

    step_stop_1 = lambda self: self._stop("stop_1")  # noqa: E731
    step_stop_2 = lambda self: self._stop("stop_2")  # noqa: E731
    step_stop_3 = lambda self: self._stop("stop_3")  # noqa: E731

    def step_problem_list(self):
        for_report = bool(self.state.get("out_of_money"))
        result = self.call("problem_pro", "problem_list", {"candidates": self._work("candidates")}, for_report=for_report)
        problems = result.output.get("problems", [])
        cap = int(self.config["limits"]["problems_shaped_max"])
        if len(problems) > cap:
            self._gaps(f"{len(problems) - cap} more problems were found. Only {cap} are shaped.")
        self._work("problems", {"list": problems[:cap]})

    def step_solution_check(self):
        rounds = int(self.config["limits"]["solution_pro_feedback_rounds"])
        for number in range(rounds):
            self.counters.use_once("solution_pro_feedback_rounds", "", f"round{number}")
            out = self.call("solution_pro", "solution_check", {"problems": self._work("problems")}).output
            kept, dropped = self._feedback(out.get("feedback", []), "solution_pro")
            if not kept:
                if "already raised once" in dropped:  # the same point is still open: it becomes a listed gap
                    break
                return
            self._work("sp_feedback", {"items": kept})
            revised = self.call("problem_pro", "problem_revise", {"feedback": kept, "problems": self._work("problems")})
            if not revised.output.get("failed") and revised.output.get("problems"):
                cap = int(self.config["limits"]["problems_shaped_max"])
                self._work("problems", {"list": revised.output["problems"][:cap]})
        self._gaps("Solution PRO feedback still open after the last round. Missing research is listed for the owner.")
        self.budget.close_pot("problem_pro")

    def step_checker_2(self):
        self._write_reports(("problems",), "problem_pro")
        self._check(("problems",), "problem_pro")

    def step_solutions(self):
        out = self.call("solution_pro", "solutions", {"problems": self._work("problems")}).output
        clean, stripped = [], 0
        for option in out.get("options", []):
            stripped += len(RANKING_KEYS & set(option))
            clean.append({k: v for k, v in option.items() if k not in RANKING_KEYS})
        if stripped:
            self.project.log(f"Removed {stripped} ranking/recommendation fields from the solutions.")
        self._work("solutions", {"options": clean})
        self.budget.close_pot("solution_pro")

    def step_checker_3(self):
        self._write_reports(("solutions",), "solution_pro")
        self._check(("solutions",), "solution_pro")

    def step_close_down(self):
        open_windows = {}
        logins = {}
        for e in self.project.read_jsonl("changes.jsonl"):
            if e["what"] == "window_opened":
                open_windows[e["id"]] = e
            elif e["what"] == "window_closed":
                open_windows.pop(e["id"], None)
            elif e["what"] == "login_saved":
                logins[e["vendor"]] = e
            elif e["what"] == "login_deleted":
                logins.pop(e["vendor"], None)
        for wid in open_windows:
            self.project.record("window_closed", id=wid, by="close down")
        for vendor, e in logins.items():
            self.project.delete(e["path"])
            self.project.record("login_deleted", vendor=vendor)
        self.budget.close_pot("checker")

    # ---- the owner's answers (called by the commands, never by an agent) --
    def answer(self, item: int, choice: str, comment: str = "") -> str:
        with ProjectLock(self.project):
            pending = self.state["pending"]
            if not 0 <= item < len(pending):
                raise ValueError("There is no waiting item with that number.")
            entry = pending[item]
            self.project.append_jsonl("owner_commands.jsonl", {
                "at": self.project.stamp(), "command": "answer", "item": entry, "choice": choice, "comment": comment})
            if entry["kind"] == "network":
                if choice != "yes":
                    return "Not on a safe network: the project stays paused."
                self.state["network_ok"] = True
                pending.pop(item)
            elif entry["kind"] == "review":
                if choice == "end":
                    return self._answer_stop(item, {"name": "review", "reports": []}, "end", comment)
                if choice != "approve":
                    raise ValueError("Answer with approve or end.")
                pending.pop(item)
                self.state["reviewed"] = self.state.get("reviewed", []) + [entry["name"]]
            elif entry["kind"] == "stop":
                return self._answer_stop(item, entry, choice, comment)
            elif entry["kind"] == "card":
                already = self.approvals.answered(entry["id"])  # a crash can land between saving the answer and clearing the item
                if already is None:
                    self.approvals.decide(entry["id"], choice)
                pending.pop(item)
                if already is not None:
                    self._set(pending=pending)
                    return f"This card was already answered ({already}). The first answer stands."
            self._set(pending=pending)
            return "Saved."

    def _answer_stop(self, item: int, entry: dict, choice: str, comment: str) -> str:
        pending = self.state["pending"]
        if choice == "approve":
            pending.pop(item)
            self._set(step=self.state["step"] + 1, pending=pending)
            return "Approved."
        if choice == "end":
            pending.clear()
            self._set(status="ended", step=len(STEPS), pending=pending, stop_reason="You ended the project.")
            self.project.record("project_ended")
            self.budget.close_pot("checker")
            changelog.build(self.project)
            return "Project ended."
        if choice == "send_back":
            for report in entry["reports"]:
                try:
                    self.counters.use("owner_send_back_rounds_per_report", report)
                except LimitReached:
                    return f"'{report}' was already sent back once, so it can't go back again. Approve or end."
            pending.pop(item)
            back_to = {"stop_1": "pass2", "stop_2": "problem_list", "stop_3": "solutions"}[entry["name"]]
            self._set(step=STEPS.index(back_to), pending=pending, status="stopped")
            self._work("owner_comment", {**self._work("owner_comment"), entry["name"]: comment})
            if entry["name"] == "stop_1":  # make the researchers do their one extra round
                for role in ("competitor_researcher", "customer_researcher"):
                    self.project.delete(f"work/{role}_pass2.json")
                    for leftover in sorted(self.project.path("work").glob(f"{role}_pass2_*.json")):
                        self.project.delete(f"work/{leftover.name}")
            return "Sent back. Use 'resume' to run the one extra round."
        raise ValueError("Answer with approve, send_back or end.")

    def allow_more(self, limit: str, amount: float) -> str:
        with ProjectLock(self.project):
            new = config_mod.with_more(self.config, limit, amount)
            self.project.append_jsonl("owner_commands.jsonl", {
                "at": self.project.stamp(), "command": "allow-more", "limit": limit, "amount": amount,
                "was": self.config["limits"][limit], "now": new["limits"][limit]})
            self.project.write_json("config.json", new)
            self.config = new
            self.counters.limits = new["limits"]
            self.budget.configure(new)
            return f"'{limit}' is now {new['limits'][limit]}."
