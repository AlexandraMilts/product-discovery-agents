"""The commit-time scan must stop secret-shaped content and words from the owner's private list, and let ordinary files through.
Throwaway git repos only. The words used here are invented."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
FAKE_KEY = "sk-ant-" + "Zq9-" * 12


class Repo:
    def __init__(self, tmp_path, words=None):
        self.path = tmp_path / "repo"
        self.ws = tmp_path / "ws"
        self.ws.mkdir()
        self.path.mkdir()
        (self.path / "scripts").mkdir()
        for name in ("scan_for_secrets.py", "install_git_hooks.py"):
            shutil.copy(SCRIPTS / name, self.path / "scripts" / name)
        self.env = {**os.environ, "DISCOVERY_WORKSPACE": str(self.ws)}
        if words is not None:
            (self.ws / "private_words.txt").write_text("# my private words\n" + "\n".join(words) + "\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("config", "user.name", "Test"); self.git("config", "user.email", "test@example.com")

    def git(self, *args, check=True):
        return subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True, env=self.env, check=check)

    def stage(self, name, content):
        (self.path / name).parent.mkdir(parents=True, exist_ok=True)
        (self.path / name).write_text(content, encoding="utf-8")
        self.git("add", name)

    def scan(self, *args):
        done = subprocess.run([sys.executable, str(self.path / "scripts" / "scan_for_secrets.py"), *args], cwd=self.path,
                              capture_output=True, text=True, env=self.env)
        return done.returncode, done.stdout


def test_an_ordinary_file_passes(tmp_path):
    r = Repo(tmp_path, words=["zorbix"])
    r.stage("a.py", "x = 1\nemail = 'someone@example.com'\nfake = 'robin@owner-co.example'\n")
    code, out = r.scan()
    assert code == 0 and "clean" in out


@pytest.mark.parametrize("content", [
    f"key = '{FAKE_KEY}'",
    "t = 'ghp_" + "a1B2" * 6 + "'",
    "aws = 'AKIA" + "ABCDEFGHIJKLMNOP" + "'",
    "password = '" + "hunter2" + "hunter2'",
    "-----BEGIN RSA " + "PRIVATE KEY-----",
    "write to real.person" + "@somecompany" + ".com please",
])
def test_secret_shaped_content_stops_the_commit_and_the_value_is_not_printed(tmp_path, content):
    r = Repo(tmp_path, words=["zorbix"])
    r.stage("b.txt", content)
    code, out = r.scan()
    assert code == 1 and "FOUND" in out and "b.txt:1" in out
    for secret in (FAKE_KEY, "hunter2hunter2", "real.person"):
        assert secret not in out


def test_a_word_from_the_private_list_stops_the_commit_and_is_never_printed(tmp_path):
    r = Repo(tmp_path, words=["plainword", "Zorbix Quartz"])
    r.stage("notes.md", "fine line\nwe talked to the ZORBIX quartz team\n")
    code, out = r.scan()
    assert code == 1 and "notes.md:2" in out and "private word no. 2 from your list" in out
    assert "zorbix" not in out.lower() and "quartz" not in out.lower()  # the word itself is never shown


def test_a_private_word_in_a_file_name_is_found_too(tmp_path):
    r = Repo(tmp_path, words=["zorbix"])
    r.stage("docs/zorbix-plan.md", "nothing special\n")
    code, out = r.scan()
    assert code == 1 and "in the file name" in out and "zorbix" not in out.lower()


def test_what_counts_is_the_staged_version_not_the_working_copy(tmp_path):
    r = Repo(tmp_path, words=["zorbix"])
    r.stage("a.txt", "clean\n")
    (r.path / "a.txt").write_text("now it says zorbix\n", encoding="utf-8")  # edited after staging, not staged
    assert r.scan()[0] == 0
    r.stage("a.txt", "staged with zorbix\n")
    (r.path / "a.txt").write_text("clean again in the working copy\n", encoding="utf-8")
    assert r.scan()[0] == 1


def test_a_commit_message_with_a_private_word_is_stopped(tmp_path):
    r = Repo(tmp_path, words=["zorbix"])
    message = tmp_path / "msg.txt"
    message.write_text("Add the zorbix report\n", encoding="utf-8")
    code, out = r.scan("--message-file", str(message))
    assert code == 1 and "the commit message" in out and "zorbix" not in out.lower()
    message.write_text("Add the report\n", encoding="utf-8")
    assert r.scan("--message-file", str(message))[0] == 0


def test_without_a_private_list_it_says_so_and_the_hooks_refuse_to_run_unprotected(tmp_path):
    r = Repo(tmp_path, words=None)
    r.stage("a.txt", "fine\n")
    code, out = r.scan()
    assert code == 0 and "no private word list was found" in out  # a visitor's clone: keys are still checked
    code, out = r.scan("--require-list")
    assert code == 1 and "list is required" in out


def test_the_installed_hooks_really_block_a_commit(tmp_path):
    r = Repo(tmp_path, words=["zorbix"])
    subprocess.run([sys.executable, str(r.path / "scripts" / "install_git_hooks.py")], cwd=r.path, check=True, capture_output=True)
    r.stage("clean.txt", "all fine\n")
    assert r.git("commit", "-m", "Add a clean file", check=False).returncode == 0
    r.stage("leak.txt", "the zorbix plan\n")
    blocked = r.git("commit", "-m", "Add notes", check=False)
    assert blocked.returncode != 0 and "private word" in blocked.stdout + blocked.stderr
    assert "zorbix" not in (blocked.stdout + blocked.stderr).lower()
    r.git("reset", "-q", "leak.txt"); (r.path / "leak.txt").unlink()
    r.stage("key.txt", f"k = '{FAKE_KEY}'\n")
    assert r.git("commit", "-m", "Add a key", check=False).returncode != 0
    r.git("reset", "-q", "key.txt"); (r.path / "key.txt").unlink()
    r.stage("ok2.txt", "fine\n")
    assert r.git("commit", "-m", "Mention zorbix in the message", check=False).returncode != 0  # the message hook
    assert r.git("commit", "-m", "A fine message", check=False).returncode == 0
    assert r.git("log", "--oneline").stdout.count("\n") == 2


def test_the_hook_installer_refuses_a_folder_that_is_not_a_repository(tmp_path):
    shutil.copytree(SCRIPTS, tmp_path / "scripts")
    done = subprocess.run([sys.executable, str(tmp_path / "scripts" / "install_git_hooks.py")], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode != 0 and "not a git repository" in done.stderr + done.stdout
