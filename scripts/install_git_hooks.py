"""Installs the two local git hooks that run the secret and private-word scan. Hooks are not part of the repository,
so run this once in every fresh clone:   .venv\\Scripts\\python.exe scripts\\install_git_hooks.py
"""
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRE_COMMIT = '#!/bin/sh\n"{python}" "{script}" --require-list || exit 1\n'
COMMIT_MSG = '#!/bin/sh\n"{python}" "{script}" --require-list --message-file "$1" || exit 1\n'


def install(repo: Path = ROOT, python: str | None = None) -> list[Path]:
    hooks = Path(repo) / ".git" / "hooks"
    if not hooks.is_dir():
        raise SystemExit(f"{repo} is not a git repository (no .git/hooks folder).")
    python = (python or sys.executable).replace("\\", "/")
    script = (Path(repo) / "scripts" / "scan_for_secrets.py").as_posix()
    written = []
    for name, template in (("pre-commit", PRE_COMMIT), ("commit-msg", COMMIT_MSG)):
        path = hooks / name
        path.write_text(template.format(python=python, script=script), encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        written.append(path)
    return written


if __name__ == "__main__":
    for path in install():
        print("Installed", path)
