"""CHANGE_LOG.md. Written by the runner, never by an agent. Safe to rebuild at any time."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .store import Project

NOTE = ("Chrome and Windows also make small temporary files (caches, crash data) that can't be listed "
        "one by one. They are not in this list.")


def fingerprint(project: Project, relative: str) -> str:
    return hashlib.sha256(project.path(relative).read_bytes()).hexdigest()


def note_owner_files(project: Project) -> None:
    """Remember files that are in the folder but were not made by the runner (for example, pasted threads)."""
    if not project.exists("folder_before.json"):
        return
    before = project.read_json("folder_before.json", {})
    new = {f: fingerprint(project, f) for f in sorted(project.files_on_disk())
           if f not in project.known_files() and f not in before and f != "folder_before.json"}
    if new:
        project.write_json("folder_before.json", {**before, **new})


def take_before_picture(project: Project) -> None:
    project.write_json("folder_before.json", {})
    note_owner_files(project)


def adopt_leftovers(project: Project) -> tuple[list[str], list[str]]:
    """Files announced before a write that was cut short. If the file is there, it counts as created."""
    on_disk = project.files_on_disk()
    recovered = sorted(f for f in project.pending_files() if f in on_disk)
    for relative in recovered:
        project.confirm_file(relative)
    return recovered, sorted(project.pending_files() - on_disk)


def build(project: Project) -> str:
    recovered, never_written = adopt_leftovers(project)
    entries = project.read_jsonl("changes.jsonl")
    root = project.root
    before = project.read_json("folder_before.json", {})
    created, deleted, windows, logins, downloads, installs, accounts, open_items = [], [], {}, {}, [], [], [], []
    for e in entries:
        what = e["what"]
        if what == "file_created":
            created.append(e["path"])
        elif what == "file_deleted":
            deleted.append(e["path"])
        elif what == "window_opened":
            windows[e["id"]] = [e, None]
        elif what == "window_closed" and e["id"] in windows:
            windows[e["id"]][1] = e["at"]
        elif what == "login_saved":
            logins[e["vendor"]] = [e, None]
        elif what == "login_deleted" and e["vendor"] in logins:
            logins[e["vendor"]][1] = e["at"]
        elif what == "download":
            downloads.append(e)
        elif what == "software_changed":
            installs.append(e)
        elif what == "account_opened":
            accounts.append(e)
    on_disk = project.files_on_disk() - {"CHANGE_LOG.md"}
    alive = {f for f in created if f in on_disk}
    changed = sorted(f for f, h in before.items() if f in on_disk and fingerprint(project, f) != h)
    untracked = sorted(on_disk - set(project.known_files()) - project.pending_files() - set(before))
    missing = sorted(f for f in project.known_files() if f not in on_disk and f != "CHANGE_LOG.md")
    for wid, (opened, closed) in windows.items():
        if closed is None:
            open_items.append(f"Browser window {wid} ({opened.get('site', '?')}) was not closed.")
    for vendor, (saved, gone) in logins.items():
        if gone is None:
            open_items.append(f"Trial login for {vendor} is still saved at {root / saved['path']}.")
    state = project.read_json("state.json", {})
    if state.get("status") in ("running", "stopping"):
        open_items.append("The run did not finish cleanly. Use 'discovery resume' to carry on.")

    def lines(items, empty="None."):
        return [f"- {i}" for i in items] or [empty]

    out = [f"# Change log: {root.name}", "", f"Written: {project.stamp()}", f"Project folder: {root}", ""]
    out += ["## Files and folders created", *lines(f"{root / f}" for f in sorted(alive)), ""]
    out += ["## Files changed that existed before the run", *lines(f"{root / f}" for f in changed), ""]
    out += ["## Files deleted", *lines(f"{root / f}" for f in sorted(set(deleted))), ""]
    out += ["## Browser windows"]
    out += lines(f"Window {w} ({o.get('site', '?')}): opened {o['at']}, "
                 f"{'closed ' + c if c else 'NOT CLOSED'}" for w, (o, c) in windows.items())
    out += ["", "## Trial logins saved"]
    out += lines(f"{v}: saved {s['at']}, {'deleted ' + g if g else 'NOT DELETED'}" for v, (s, g) in logins.items())
    out += ["", "## Downloads"]
    out += lines(f"{d['name']} from {d['source']}, saved as {root / d['path']}" for d in downloads)
    out += ["", "## Software or settings changed"]
    out += lines(f"{i['what_changed']} ({i['how_to_undo']})" for i in installs)
    out += ["", "## Online accounts opened"]
    out += lines(f"{a['vendor']}: opened {a['at']}, trial ends {a.get('trial_ends', 'unknown')}" for a in accounts)
    out += ["", "## Still open or running", *lines(open_items), ""]
    out += ["## Check against the folder"]
    if untracked or missing:
        out += lines([f"WARNING: in the folder but not in the journal: {f}" for f in untracked]
                     + [f"WARNING: in the journal but missing from the folder: {f}" for f in missing])
    else:
        out += ["The journal matches the folder before and after the run."]
    if recovered or never_written:
        out += ["", "## Left by a stop or crash"]
        out += lines([f"Finished after the stop and kept: {root / f}" for f in recovered]
                     + [f"Planned but never written, because the run stopped first: {f}" for f in never_written])
    out += ["", NOTE, ""]
    text = "\n".join(out)
    project.write_text("CHANGE_LOG.md", text)
    return text


def mismatches(project: Project) -> tuple[list[str], list[str]]:
    on_disk = project.files_on_disk() - {"CHANGE_LOG.md"}
    before = project.read_json("folder_before.json", {})
    return (sorted(on_disk - set(project.known_files()) - project.pending_files() - set(before)),
            sorted(f for f in project.known_files() if f not in on_disk and f != "CHANGE_LOG.md"))
