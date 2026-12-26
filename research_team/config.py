"""Reads config.toml and checks that it makes sense."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POTS = ("competitor", "customer", "problem_pro", "solution_pro", "checker")
# Which pot of money each agent spends from.
ROLE_POT = {
    "competitor_researcher": "competitor",
    "hands_on_tester": "competitor",
    "customer_researcher": "customer",
    "problem_pro": "problem_pro",
    "solution_pro": "solution_pro",
    "checker": "checker",
}


class ConfigError(Exception):
    pass


def load(path: Path | None = None) -> dict:
    with open(path or ROOT / "config.toml", "rb") as handle:
        config = tomllib.load(handle)
    check(config)
    return config


def for_project(project) -> dict:
    """The settings and limits saved with one project. Real calls use these, never the main config.toml
    (which only gives the starting values for a new project). Older projects without a saved copy fall back to it."""
    saved = project.read_json("config.json") if project is not None else None
    return saved if saved else load()


def with_companies(config: dict, number: int) -> dict:
    """A copy for one new project that studies this many companies."""
    if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= 10:
        raise ConfigError("The number of companies must be a whole number from 1 to 10.")
    changed = copy.deepcopy(config)
    changed["limits"]["companies_max"] = number
    check(changed)
    return changed


def check(config: dict) -> None:
    limits = config["limits"]
    for name, value in limits.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ConfigError(f"Limit '{name}' must be a number of 0 or more.")
    split = config["budget"]["split"]
    if set(split) != set(POTS):
        raise ConfigError("The budget split must name exactly: " + ", ".join(POTS))
    planned = sum(split.values()) * limits["project_budget_usd"] + limits["report_reserve_usd"]
    if planned > limits["project_budget_usd"] + 1e-6:
        raise ConfigError("The budget split plus the report reserve is more than the budget.")
    for role in ROLE_POT:
        if role not in config["models"]:
            raise ConfigError(f"No model is set for '{role}'.")


def scaled(config: dict, budget: float) -> dict:
    """A copy for one new project with its own cap. The reserve and the warning scale with it."""
    top = float(config["limits"]["project_budget_usd"])
    if not 0 < budget <= top:
        raise ConfigError(f"The budget for a new project must be more than 0 and at most ${top:g}.")
    changed = copy.deepcopy(config)
    changed["limits"]["project_budget_usd"] = budget
    changed["limits"]["report_reserve_usd"] = round(budget * 0.10, 4)
    changed["limits"]["budget_warning_usd"] = round(budget * 0.80, 4)
    check(changed)
    return changed


def with_more(config: dict, limit: str, extra: float) -> dict:
    """A copy of the config with one limit raised. Only the owner's command calls this."""
    if limit not in config["limits"]:
        raise ConfigError(f"There is no limit called '{limit}'.")
    if not extra > 0 or extra == float("inf"):
        raise ConfigError("The extra amount must be more than 0.")
    changed = copy.deepcopy(config)
    old = changed["limits"][limit]
    if isinstance(old, int) and float(extra).is_integer():
        extra = int(extra)
    elif limit not in ("project_budget_usd", "budget_warning_usd", "report_reserve_usd"):
        raise ConfigError(f"'{limit}' needs a whole number.")
    changed["limits"][limit] = old + extra
    check(changed)
    return changed
