# Rules for this project (read every session)

## Keep the project general and the owner's data private
- The agent must work for **any product or industry**. No company, industry or personal names in code, tests, settings, docs or commit messages. Tests use invented names.
- **All project data lives in the workspace folder**, outside the code folder (set with `discovery workspace set <folder>`, remembered in the git-ignored `local.toml`). Briefs, projects, checks, logs and notes go there. Never write data into the code folder.
- The owner's list of private words lives in the workspace folder (`private_words.txt`), never in the repository. Never print a private word or a secret; say the file, the line and the kind.

## Git
- **Nothing is pushed to GitHub, and no remote is added, until the owner says yes in chat.** The first commit also waits for the owner to see the full file list and say yes.
- **One change per commit.** Commit after each finished change, with a short plain message in everyday words. End the message with the attribution line the session gives.
- **Commit only when the free tests pass:** `.\.venv\Scripts\python.exe -m pytest tests --ignore=tests/test_kill.py -q`. If any test fails, do not commit; say what failed.
  If the change touches the runner, budget, store, approvals or evidence code, also run the crash test (`tests/test_kill.py`, slow, in the background, in chunks) before committing, or say plainly that it was not run.
- **The commit scan:** `scripts/scan_for_secrets.py` runs from git hooks (install them in a fresh clone with `scripts/install_git_hooks.py`). It blocks keys, tokens, passwords, real-looking emails and any private word. Run it yourself before committing. Never use `--no-verify` or otherwise skip a hook.
- Stage files by name. Never `git add -A` or `git add .`. Check `git status` first: nothing from the workspace, browser profiles, evidence databases, screenshots, trial logins, `.env` files or `local.toml` may be staged.
- **Commit identity:** use the owner's GitHub no-reply email, set in this repository's git config. Never use a work email. If it is not set, ask the owner for it.
- **Never rewrite or delete history without asking the owner first.** No `git reset --hard`, no `rebase`, no `commit --amend` of an earlier commit, no force-push, no deleting branches or tags, no `filter-branch`. To undo something, make a new commit that reverses it.

## Money and services
- Do not set up GitHub Actions, CI services, or any other paid or hosted service. Everything runs free on this machine.
- No paid AI call without the owner's go-ahead. State the cap first.

## Secrets and privacy
- Secrets (the API key, logins, the owner's details) live only in the OS keychain. Never ask the owner to paste a secret into chat, and never write one to a file, log or commit.
