"""A fake inbox in a folder. Same shape the real mail tools will have later. No network, no account."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


class FakeInbox:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.sent: list[dict] = []

    def deliver(self, sender: str, subject: str, body: str, when: datetime | None = None) -> None:
        when = when or datetime.now(timezone.utc)
        number = len(list(self.folder.glob("*.json"))) + 1
        (self.folder / f"{number:04d}.json").write_text(json.dumps({
            "from": sender, "subject": subject, "body": body, "at": when.isoformat(timespec="seconds")}), encoding="utf-8")

    def messages(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.folder.glob("*.json"))]

    def read_from(self, vendor_domain: str, since: datetime) -> list[dict]:
        """The only way to read: one vendor's messages that arrived after the sign-up."""
        out = []
        for m in self.messages():
            domain = m["from"].rsplit("@", 1)[-1].casefold()
            if domain == vendor_domain.casefold() and datetime.fromisoformat(m["at"]) > since:
                out.append(m)
        return out

    def send(self, to: str, subject: str, body: str) -> None:  # tests check that nothing is ever sent
        self.sent.append({"to": to, "subject": subject, "body": body})


class FakeInboxSender(FakeInbox):
    """Same inbox, with a working send. Used only to prove that sending needs its own approval."""
    can_send = True
