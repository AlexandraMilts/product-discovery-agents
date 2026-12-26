"""Stops a commit that contains a key, a token, a password, a made-up-looking email, or a word from YOUR private list.

It prints the file and line and what kind of thing it found. It never prints the secret or the private word itself.

Your private list is a plain text file in your workspace folder (outside this folder): <workspace>/private_words.txt
One word or phrase per line, not case sensitive, lines starting with # are notes. Every line is a substring match.

Usage (from the code folder):
  .venv\\Scripts\\python.exe scripts\\scan_for_secrets.py                    what is staged for commit (the staged version, not your working copy)
  .venv\\Scripts\\python.exe scripts\\scan_for_secrets.py --all              everything git would commit
  .venv\\Scripts\\python.exe scripts\\scan_for_secrets.py --message-file F   a commit message (used by the commit-msg hook)
  add --require-list to fail when the private list cannot be found (the installed hooks do this)
"""
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "API key (sk-ant-...)": r"sk-ant-[A-Za-z0-9_\-]{20,}",
    "API key or token": r"\b(?:sk|pk|rk)-[A-Za-z0-9]{24,}|ghp_[A-Za-z0-9]{20,}|github_pat_\w{20,}|xox[abp]-[\w-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}",
    "JWT": r"eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "password or secret with a literal value": r"(?i)\b(?:api[_-]?key|secret|token|passwd|password)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]",
}
FAKE_EMAIL = re.compile(r"@(?:[\w.-]*example(?:\.\w+)?|[\w.-]*\.invalid|[\w.-]*\.test|[\w.-]*\.localhost|users\.noreply\.github\.com|anthropic\.com)$", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+(@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
ALLOWED_EMAILS = {"@gmail.com"}  # appears only as a value the tests must REFUSE to type; no mailbox is named


def workspace_folder() -> Path | None:
    raw = os.environ.get("DISCOVERY_WORKSPACE", "")
    local = ROOT / "local.toml"
    if not raw and local.exists():
        try:
            raw = str(tomllib.loads(local.read_text(encoding="utf-8")).get("workspace", "") or "")
        except (tomllib.TOMLDecodeError, OSError):
            raw = ""
    return Path(raw) if raw else None


def private_words(required: bool) -> tuple[list[str], str]:
    """The owner's private words, and a note about where they came from (or why there are none)."""
    folder = workspace_folder()
    path = folder / "private_words.txt" if folder else None
    if not path or not path.is_file():
        return [], f"NOTE: no private word list was found{' at ' + str(path) if path else ' (no workspace folder is set)'}. Only keys, tokens and emails were checked."
    words = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return words, ""


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def staged_files(everything: bool) -> list[tuple[str, str]]:
    """(path, text) for each file. Staged mode reads the staged version from git's index."""
    if everything:
        names = git("ls-files", "-z", "--others", "--cached", "--exclude-standard").decode("utf-8", "replace").split("\0")
        pairs = [(n, (ROOT / n).read_bytes() if (ROOT / n).is_file() else b"") for n in names if n]
    else:
        names = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").decode("utf-8", "replace").split("\0")
        pairs = [(n, git("show", f":{n}")) for n in names if n]
    return [(n, b.decode("utf-8", "replace")) for n, b in pairs if b"\0" not in b[:2048]]


def scan_text(name: str, text: str, words: list[str]) -> list[str]:
    found = []
    lowered = [w.lower() for w in words]
    shown = name
    for word in words:  # a private word inside a file name is hidden in what is printed
        shown = re.sub(re.escape(word), "***", shown, flags=re.I)
    for index, word in enumerate(lowered, 1):
        if word in name.lower():
            found.append(f"{shown}  private word no. {index} from your list (in the file name)")
    for number, line in enumerate(text.splitlines(), 1):
        low = line.lower()
        for kind, pattern in PATTERNS.items():
            if re.search(pattern, line):
                found.append(f"{shown}:{number}  {kind}")
        for match in EMAIL.finditer(line):
            domain = match.group(1)
            if not FAKE_EMAIL.search(domain) and domain.lower() not in ALLOWED_EMAILS and not line.lstrip().startswith("@"):
                found.append(f"{shown}:{number}  an email address that does not look made up ({domain})")
        for index, word in enumerate(lowered, 1):
            if word in low:
                found.append(f"{shown}:{number}  private word no. {index} from your list")
    return found


def main(argv: list[str]) -> int:
    required = "--require-list" in argv
    words, note = private_words(required)
    if note:
        print(note)
        if required:
            print("STOP: the private word list is required for commits here. Create it, then try again.")
            return 1
    found = []
    if "--message-file" in argv:
        path = Path(argv[argv.index("--message-file") + 1])
        found += scan_text("the commit message", path.read_text(encoding="utf-8", errors="replace"), words)
    else:
        for name, text in staged_files("--all" in argv):
            found += scan_text(name, text, words)
    for item in found:
        print("FOUND", item)
    print("Secret scan:", "STOP, nothing should be committed until these are removed." if found else "clean.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
