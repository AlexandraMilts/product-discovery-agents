"""Counters that survive a restart."""
from __future__ import annotations

from .store import Project


class LimitReached(Exception):
    def __init__(self, limit: str, detail: str = ""):
        self.limit = limit
        self.detail = detail
        super().__init__(f"Limit reached: {limit}" + (f" ({detail})" if detail else ""))


class Counters:
    FILE = "counters.json"

    def __init__(self, project: Project, limits: dict):
        self.project = project
        self.limits = limits
        self.values: dict[str, int] = project.read_json(self.FILE, {})

    def used(self, limit: str, key: str = "") -> int:
        return self.values.get(f"{limit}|{key}", 0)

    def left(self, limit: str, key: str = "") -> int:
        return max(0, int(self.limits[limit]) - self.used(limit, key))

    def use(self, limit: str, key: str = "") -> int:
        """Count one use. It is saved before the action happens, so a crash can't give it back."""
        if self.left(limit, key) <= 0:
            raise LimitReached(limit, key)
        name = f"{limit}|{key}"
        self.values[name] = self.values.get(name, 0) + 1
        self.project.write_json(self.FILE, self.values)
        return self.values[name]

    def use_once(self, limit: str, key: str, token: str) -> int:
        """Like use(), but the same piece of work counts once, even if a crash makes it run again.
        The count and the token are saved in one write, so no crash can split them."""
        mark = f"token|{limit}|{key}|{token}"
        name = f"{limit}|{key}"
        if mark in self.values:
            return self.values.get(name, 0)
        if self.left(limit, key) <= 0:
            raise LimitReached(limit, key)
        self.values[name] = self.values.get(name, 0) + 1
        self.values[mark] = 1
        self.project.write_json(self.FILE, self.values)
        return self.values[name]
