"""Trial logins: one file per vendor, loaded only in that vendor's window, deleted at close down.
The password is generated here. No agent ever sees it, and no log or report contains it."""
from __future__ import annotations

from .store import Project
from .vault import new_password


class TrialLogins:
    def __init__(self, project: Project):
        self.project = project

    @staticmethod
    def key(vendor: str) -> str:
        return "".join(c if c.isalnum() else "-" for c in vendor.casefold()).strip("-")[:40] or "vendor"

    def _path(self, vendor: str) -> str:
        return f"logins/{self.key(vendor)}.json"

    def password(self, vendor: str) -> str:
        """Creates the login on first use. Returns the password to the TOOL only."""
        path = self._path(vendor)
        saved = self.project.read_json(path, None)
        if saved:
            return saved["password"]
        value = new_password()
        self.project.write_json(path, {"vendor": vendor, "password": value, "created": self.project.stamp()})
        self.project.record("login_saved", vendor=self.key(vendor), path=path)
        return value

    def exists(self, vendor: str) -> bool:
        return self.project.exists(self._path(vendor))
