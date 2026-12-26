"""All reading and writing of project files. Nothing can be written outside the project folder."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

FOLDERS = ("snapshots", "screenshots", "downloads", "paste_in", "reports", "trial_logins", "work")
TEMP_SUFFIX = ".tmp~"
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


class OutsideProject(Exception):
    pass


class AlreadyRunning(Exception):
    pass


class DamagedFile(Exception):
    pass


def check_name(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,49}", name) or name in RESERVED:
        raise ValueError("Use a short name with small letters, numbers and dashes, such as 'my-project'.")
    return name


class Project:
    def __init__(self, root: Path, clock=time.time, fault=None):
        self.root = Path(root).resolve()
        self.clock = clock
        self._fault = fault or (lambda point: None)  # tests use this to kill the run at any point
        self._state: tuple[set[str], set[str]] | None = None  # (files that exist, files announced but not confirmed)

    # ---- time -------------------------------------------------------------
    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def fault(self, point: str) -> None:
        self._fault(point)

    # ---- paths ------------------------------------------------------------
    def path(self, relative: str | Path) -> Path:
        text = str(relative)
        if ":" in text or Path(text).is_absolute():
            raise OutsideProject(f"Not allowed: {text}")
        full = (self.root / text).resolve()
        if full != self.root and self.root not in full.parents:
            raise OutsideProject(f"Not allowed outside the project folder: {text}")
        return full

    def exists(self, relative: str) -> bool:
        return self.path(relative).exists()

    # ---- change journal ---------------------------------------------------
    def _journal(self) -> tuple[set[str], set[str]]:
        if self._state is None:
            known: set[str] = set()
            pending: set[str] = set()
            for entry in self.read_jsonl("changes.jsonl"):
                if entry["what"] == "file_pending":
                    pending.add(entry["path"])
                elif entry["what"] == "file_created":
                    known.add(entry["path"])
                    pending.discard(entry["path"])
                elif entry["what"] == "file_deleted":
                    known.discard(entry["path"])
            self._state = (known, pending)
        return self._state

    def known_files(self) -> set[str]:
        """Files the journal says exist now."""
        return self._journal()[0]

    def pending_files(self) -> set[str]:
        """Files announced before a write that were never confirmed (the run was cut short)."""
        return self._journal()[1]

    def record(self, what: str, **details) -> None:
        """Write one change to the journal, at the moment it happens."""
        self._append("changes.jsonl", {"at": self.stamp(), "what": what, **details})
        known, pending = self._journal()
        if "changes.jsonl" not in known:
            known.add("changes.jsonl")
            self._append("changes.jsonl", {"at": self.stamp(), "what": "file_created", "path": "changes.jsonl"})

    def register_file(self, relative: str) -> None:
        """Say a file is about to be written. Confirmed afterwards by confirm_file."""
        key = Path(relative).as_posix()
        known, pending = self._journal()
        if key not in known and key not in pending:
            self.record("file_pending", path=key)
            pending.add(key)

    def confirm_file(self, relative: str) -> None:
        """Say a file now exists."""
        key = Path(relative).as_posix()
        known, pending = self._journal()
        if key not in known:
            self.record("file_created", path=key)
            known.add(key)
            pending.discard(key)

    # ---- writing ----------------------------------------------------------
    def write_bytes(self, relative: str, data: bytes) -> Path:
        """Replace a file in one move, so a crash leaves the old or the new file, never half."""
        target = self.path(relative)
        self.register_file(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + TEMP_SUFFIX)
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        self.fault("before replace " + target.name)
        _retry(lambda: os.replace(temp, target))
        self.fault("after replace " + target.name)
        self.confirm_file(relative)
        return target

    def write_text(self, relative: str, text: str) -> Path:
        return self.write_bytes(relative, text.encode("utf-8"))

    def write_json(self, relative: str, value) -> Path:
        return self.write_text(relative, json.dumps(value, indent=1, ensure_ascii=False))

    def read_json(self, relative: str, default=None):
        path = self.path(relative)
        if not path.exists():
            return default
        try:
            return json.loads(_retry(lambda: path.read_text(encoding="utf-8")))
        except ValueError as error:
            raise DamagedFile(f"{path} can't be read. Nothing was run or spent.") from error

    def append_jsonl(self, relative: str, value: dict) -> None:
        self.register_file(relative)
        self._append(relative, value)
        self.confirm_file(relative)
        self.fault("after append " + relative)

    def _append(self, relative: str, value: dict) -> None:
        path = self.path(relative)
        line = json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n"

        def write():
            with open(path, "ab+") as handle:
                if handle.tell() > 0:
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":  # an earlier crash cut a line short
                        handle.write(b"\n")
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())

        _retry(write)

    def read_jsonl(self, relative: str) -> list[dict]:
        path = self.path(relative)
        if not path.exists():
            return []
        rows = []
        for line in _retry(lambda: path.read_text(encoding="utf-8", errors="replace")).splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue  # half a line left by a crash: it never took effect
        return rows

    def delete(self, relative: str) -> bool:
        path = self.path(relative)
        if not path.is_file():
            return False
        _retry(path.unlink)
        key = Path(relative).as_posix()
        self.record("file_deleted", path=key)
        self.known_files().discard(key)
        return True

    def log(self, message: str) -> None:
        self.register_file("runner.log")
        with open(self.path("runner.log"), "a", encoding="utf-8") as handle:
            handle.write(f"{self.stamp()}  {message}\n")
        self.confirm_file("runner.log")

    # ---- folder view ------------------------------------------------------
    def files_on_disk(self) -> set[str]:
        ignore = {"project.lock", "evidence.db-journal"}
        return {
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            # browser_profile\ holds a window's temporary files. It is deleted when the window closes.
            if p.is_file() and p.name not in ignore and not p.name.endswith(TEMP_SUFFIX)
            and p.relative_to(self.root).parts[0] != "browser_profile"
        }

    def clear_temp(self) -> None:
        """Remove half-written files left by a crash."""
        for path in self.root.rglob("*" + TEMP_SUFFIX):
            _retry(path.unlink)


class ProjectLock:
    """Stops the same project from running twice. The system frees it if the program dies."""

    def __init__(self, project: Project):
        self.path = project.path("project.lock")
        self.handle = None

    def __enter__(self):
        handle = open(self.path, "a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise AlreadyRunning("This project is already running in another window.") from None
        self.handle = handle
        return self

    def __exit__(self, *_):
        if self.handle:
            if os.name == "nt":
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            self.handle.close()
            self.handle = None


def _retry(action, tries: int = 40):
    """Windows can hold a file for a moment (virus scan, open editor). Wait up to about 2 seconds."""
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.05)
