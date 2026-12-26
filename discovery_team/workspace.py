"""Where your data lives: a folder OUTSIDE the code folder.

Briefs, projects and checks are read from and saved there, and nothing else is written into the code folder.
The folder is named in a small local file (local.toml, ignored by git) or, for tests, in the DISCOVERY_WORKSPACE variable.
Set it once:  discovery workspace set <folder>
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

from .config import ROOT

LOCAL_FILE = ROOT / "local.toml"
ENV = "DISCOVERY_WORKSPACE"
SUBFOLDERS = ("briefs", "projects", "checks")


class WorkspaceError(Exception):
    pass


def check_outside(path: Path) -> Path:
    path = Path(path).expanduser().resolve()
    code = ROOT.resolve()
    if path == code or code in path.parents:
        raise WorkspaceError(f"The workspace folder must be outside the code folder ({code}). Pick another folder.")
    if path in code.parents:
        raise WorkspaceError("The workspace folder must not contain the code folder. Pick another folder.")
    return path


def configured(local_file: Path | None = None) -> str:
    """The folder named by the environment variable or the local file, or empty."""
    if os.environ.get(ENV):
        return os.environ[ENV]
    path = Path(local_file) if local_file else LOCAL_FILE
    if path.exists():
        try:
            return str(tomllib.loads(path.read_text(encoding="utf-8")).get("workspace", "") or "")
        except (tomllib.TOMLDecodeError, OSError) as error:
            raise WorkspaceError(f"local.toml could not be read ({error}). Set the folder again: discovery workspace set <folder>")
    return ""


def folder(local_file: Path | None = None) -> Path:
    raw = configured(local_file)
    if not raw:
        raise WorkspaceError("No workspace folder is set. Choose a folder OUTSIDE the code folder and run:  discovery workspace set <folder>")
    path = check_outside(Path(raw))
    if not path.is_dir():
        raise WorkspaceError(f"The workspace folder {path} does not exist. Create it, or set it again: discovery workspace set <folder>")
    return path


def set_folder(raw: str, local_file: Path | None = None) -> Path:
    """Create the folder and its three subfolders, and remember it in the local file. The only thing written in the code folder."""
    path = check_outside(Path(raw))
    path.mkdir(parents=True, exist_ok=True)
    for name in SUBFOLDERS:
        (path / name).mkdir(exist_ok=True)
    target = Path(local_file) if local_file else LOCAL_FILE
    target.write_text("# Local setting. Ignored by git. Set it with: discovery workspace set <folder>\n"
                      f"workspace = '{path}'\n", encoding="utf-8")
    return path
