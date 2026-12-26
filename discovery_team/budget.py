"""One running total per project. Money is set aside before a call and settled after it."""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass

from .config import ROLE_POT
from .store import Project

REPORT_CALLS = 8  # four reports, each written once and checked once, share the reserve


class BudgetExhausted(Exception):
    pass


class ModelNotPriced(Exception):
    pass


@dataclass(frozen=True)
class Hold:
    id: int
    cap: float     # passed to the call as its own limit
    amount: float  # set aside: cap plus headroom


class Budget:
    FILE = "budget.json"

    def __init__(self, project: Project, config: dict):
        self.project = project
        self.configure(config)
        self._lock = threading.Lock()
        self.data = project.read_json(self.FILE, {"calls": [], "closed_pots": [], "warned": False})
        self._charge_lost_calls()

    def configure(self, config: dict) -> None:
        limits = config["limits"]
        self.total = float(limits["project_budget_usd"])
        self.reserve = float(limits["report_reserve_usd"])
        self.warning = float(limits["budget_warning_usd"])
        self.headroom = float(config["budget"]["call_headroom_usd"])
        self.minimum = float(config["budget"]["min_call_usd"])
        ceiling = config["budget"].get("call_ceiling_usd", 0)  # a number for every role, or a table per role; 0 = none
        self.ceilings = ceiling if isinstance(ceiling, dict) else {r: ceiling for r in ROLE_POT}
        self.split = config["budget"]["split"]
        self.priced = set(config["settings"]["priced_models"])

    # ---- totals -----------------------------------------------------------
    @property
    def spent(self) -> float:
        return sum(c["cost"] for c in self.data["calls"] if c["status"] == "done")

    @property
    def held(self) -> float:
        return sum(c["amount"] for c in self.data["calls"] if c["status"] == "open")

    @property
    def left(self) -> float:
        return self.total - self.spent - self.held

    def _pot_used(self, pot: str) -> float:
        return sum(
            c["cost"] if c["status"] == "done" else c["cap"]
            for c in self.data["calls"] if c["pot"] == pot
        )

    def _carried(self) -> float:
        """Unused money from finished stages, minus what later stages already took from it."""
        carried = 0.0
        for pot, part in self.split.items():
            free = part * self.total - self._pot_used(pot)
            if pot in self.data["closed_pots"] or free < 0:
                carried += free
        return max(0.0, carried)

    def _pot_free(self, pot: str) -> float:
        own = 0.0 if pot in self.data["closed_pots"] else self.split[pot] * self.total - self._pot_used(pot)
        return max(0.0, own) + self._carried()

    # ---- one call ---------------------------------------------------------
    def set_aside(self, step: str, role: str, model: str, parts: int = 1, for_report: bool = False) -> Hold:
        """Hold money for a call, or refuse. 'parts' = calls that still have to share this pot."""
        if model not in self.priced:
            raise ModelNotPriced(f"No price is known for the model '{model}', so it can't be used.")
        with self._lock:
            pot = ROLE_POT[role]
            share = self._pot_free(pot) / max(1, parts)
            free = self.left - self.headroom
            if for_report:
                share = max(share, self.reserve / REPORT_CALLS)
            else:
                free -= self.reserve
            # Round down, so many small holds can never add up to more than the total.
            ceiling = float(self.ceilings.get(role, 0)) or share  # 0 or missing = no ceiling for this role
            cap = math.floor(min(share, free, ceiling) * 10_000) / 10_000
            if cap < self.minimum:
                raise BudgetExhausted(f"Not enough money left for this step (${max(0.0, cap):.2f}).")
            hold = Hold(len(self.data["calls"]) + 1, cap, round(cap + self.headroom, 6))
            self.data["calls"].append({
                "id": hold.id, "step": step, "role": role, "pot": pot, "model": model, "cap": hold.cap,
                "amount": hold.amount, "status": "open", "cost": None, "note": "", "at": self.project.stamp(),
            })
            self._save()
            return hold

    def settle(self, hold: Hold, cost: float | None, note: str = "") -> float:
        """Record the real cost. A missing, zero or odd cost is charged in full."""
        with self._lock:
            call = self.data["calls"][hold.id - 1]
            if call["status"] != "open":
                return call["cost"]
            usable = isinstance(cost, (int, float)) and not isinstance(cost, bool) \
                and math.isfinite(cost) and cost > 0
            if not usable:
                note = (note + " Cost missing or zero: full amount charged.").strip()
            call.update(status="done", cost=float(cost) if usable else call["amount"], note=note)
            self._save()
            return call["cost"]

    def _charge_lost_calls(self) -> None:
        """After a crash nobody knows what an open call cost, so charge all of it."""
        lost = [c for c in self.data["calls"] if c["status"] == "open"]
        for call in lost:
            call.update(status="done", cost=call["amount"], note="Run stopped during this call: full amount charged.")
        if lost:
            self._save()

    # ---- stages -----------------------------------------------------------
    def close_pot(self, pot: str) -> None:
        """This stage is finished, so its unused money moves forward."""
        if pot not in self.data["closed_pots"]:
            self.data["closed_pots"].append(pot)
            self._save()

    def warning_due(self) -> bool:
        if self.spent >= self.warning and not self.data["warned"]:
            self.data["warned"] = True
            self._save()
            return True
        return False

    def _save(self) -> None:
        self.project.write_json(self.FILE, {
            **self.data, "total_usd": self.total,
            "spent_usd": round(self.spent, 6), "held_usd": round(self.held, 6),
        })
