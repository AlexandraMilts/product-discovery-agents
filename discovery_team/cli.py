"""The commands: new, run, status, stop, resume, answer, allow-more, log, clean-up."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import changelog, config as config_mod, workspace
from .agents import PracticeAgents
from .runner import Runner, STEPS
from .store import AlreadyRunning, DamagedFile, Project



def _base() -> Path:
    """Your workspace folder (outside the code folder). Briefs, projects and checks live there."""
    return workspace.folder()


def _runner(name: str) -> Runner:
    root = _base() / "projects" / name
    if not root.exists():
        raise SystemExit(f"There is no project called '{name}'. Use 'discovery new {name} ...' first.")
    mode = json.loads((root / "config.json").read_text(encoding="utf-8"))["settings"].get("agents", "practice")
    if mode in ("real", "real_researchers"):  # real researchers, tester and the two PROs. The Checker is off.
        from .real_agents import RealResearchers
        visible = bool(json.loads((root / "config.json").read_text(encoding="utf-8"))["settings"].get("visible_browser", True))
        return Runner(root, RealResearchers(headless=not visible, fallback=PracticeAgents()))
    return Runner(root, PracticeAgents())


def _question_from(brief_text: str) -> str:
    """The brief's own question line, if it has one, used only as the project's one-line label."""
    for line in brief_text.splitlines():
        low = line.strip().lstrip("#*- ").lower()
        if low.startswith("question"):
            return line.split(":", 1)[-1].strip(" *") or ""
    return ""


def _say_status(runner: Runner) -> None:
    s, b = runner.state, runner.budget
    step = STEPS[s["step"]] if s["step"] < len(STEPS) else "finished"
    print(f"Project: {s['name']}\nStatus:  {s['status']}\nStep:    {step}")
    print(f"Spent:   ${b.spent:.2f} of ${b.total:.2f} (held for running calls: ${b.held:.2f})")
    if s["stop_reason"]:
        print(f"Why it stopped: {s['stop_reason']}")
    seen = runner.project.read_json("work/in_product.json", {})
    for company, row in seen.items():
        print(f"Seen in the product itself, {company}: {row['seen']} ({row['why']})")
    for number, item in enumerate(s["pending"]):
        print(f"Waiting for you [{number}]: {item['question']}")
        if item["kind"] == "stop":
            print(f"   Read: {', '.join('reports/' + r + '.md' for r in item['reports'])}")
            print(f"   Then: discovery answer {s['name']} {number} approve | send_back \"comment\" | end")
        elif item["kind"] == "review":
            print(f"   Read: {', '.join('projects/' + s['name'] + '/' + f for f in item['read']) or 'nothing new'}")
            print(f"   Then: discovery answer {s['name']} {number} approve | end")
        elif item["kind"] == "network":
            print(f"   Then: discovery answer {s['name']} {number} yes")
    if s["status"] == "stopped_limit":
        print("Only you can allow more: discovery allow-more <project> <limit> <amount>")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="discovery", description="Product discovery agents: AI agents with a plain-Python runner and hard safety rules.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    new = sub.add_parser("new", help="Start a new project folder with a brief.")
    new.add_argument("name"); new.add_argument("question", nargs="?", default="",
                                          help="The question in a sentence. Optional when you give --brief.")
    new.add_argument("--brief", default="", metavar="FILE",
                     help="Use this whole brief file as the brief, exactly as written (no copying over brief.md afterwards).")
    new.add_argument("--decision", default=""); new.add_argument("--scope", default="")
    new.add_argument("--competes", action="store_true", help="You compete with these companies.")
    new.add_argument("--day-rate", default="", help='Optional, for example "800 EUR".')
    new.add_argument("--real", action="store_true", help="Use the real researchers (they spend real money). Without it: practice agents.")
    new.add_argument("--companies", type=int, default=None, metavar="NUMBER",
                     help="How many companies this project studies (1 to 10; default from config.toml).")
    new.add_argument("--budget", type=float, default=None, help="Money cap for this project in USD (default from config.toml).")
    for name, text in (("run", "Run a project from its saved step."), ("resume", "Carry on after a stop."),
                       ("status", "Show where a project is and what waits for you."),
                       ("stop", "Ask a running project to stop safely."),
                       ("log", "Show the end of the run log."),
                       ("clean-up", "Remove half-written files and rebuild the change log.")):
        sub.add_parser(name, help=text).add_argument("name")
    answer = sub.add_parser("answer", help="Answer something that waits for you.")
    answer.add_argument("name"); answer.add_argument("item", type=int); answer.add_argument("choice")
    answer.add_argument("comment", nargs="?", default="")
    ident = sub.add_parser("identity", help="Your own details, kept in the Windows keychain. Typed at a hidden prompt.")
    ident.add_argument("action", choices=["set", "list", "forget"])
    ident.add_argument("key", nargs="?", help="name, email, phone, company, job_title or address")
    wsp = sub.add_parser("workspace", help="Where your briefs, projects and checks are kept (a folder outside the code folder).")
    wsp.add_argument("action", choices=["set", "show"]); wsp.add_argument("folder", nargs="?", default="")
    sub.add_parser("check-browser", help="Free. Opens a visible Chrome window on a real public page, clicks, scrolls and takes a picture.")
    keyp = sub.add_parser("key", help="Your personal Anthropic API key, kept in the Windows keychain. Typed at a hidden prompt.")
    keyp.add_argument("action", choices=["set", "status", "forget"])
    more = sub.add_parser("allow-more", help="Raise one limit. Logged.")
    more.add_argument("name"); more.add_argument("limit"); more.add_argument("amount", type=float)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "check-browser":
            from . import precheck
            print("Free browser check (no AI call, no cost). A Chrome window will open. Please watch it.")
            result = precheck.run_check(_base())
            print("PASSED. Paid discovery runs may start for the next "
                  f"{config_mod.load()['settings'].get('browser_check_minutes', 60)} minutes." if result["passed"]
                  else f"FAILED: {result['error']}")
            return 0 if result["passed"] else 1
        if args.cmd == "workspace":
            if args.action == "set":
                if not args.folder:
                    raise SystemExit("Say which folder: discovery workspace set <folder>")
                print(f"Workspace folder set to {workspace.set_folder(args.folder)}\n"
                      "Briefs, projects and checks are kept there. Nothing else is written in the code folder.")
            else:
                print(f"Workspace folder: {workspace.folder()}")
            return 0
        if args.cmd == "key":
            from . import auth
            if args.action == "set":
                import getpass
                auth.save(getpass.getpass("Your Anthropic API key (hidden, saved in the Windows keychain only): "))
                print("Saved in the Windows keychain. It is never written to a file or log. Check it with: discovery key status")
            elif args.action == "status":
                print("API key:", "saved in the Windows keychain" if auth.is_saved() else "NOT saved. Run: discovery key set")
            else:
                auth.forget()
                print("The API key was removed from the Windows keychain.")
            return
        if args.cmd == "identity":
            from .vault import Vault
            vault = Vault()
            if args.action == "set":
                import getpass
                if not args.key:
                    raise SystemExit("Say which detail: discovery identity set name")
                vault.set(args.key, getpass.getpass(f"Your {args.key} (hidden, saved in the Windows keychain only): "))
                print(f"Saved '{args.key}' in the Windows keychain. It is never written to a file or log.")
            elif args.action == "list":
                print("Saved details (values are never shown):", ", ".join(vault.keys_present()) or "none")
            else:
                vault.forget()
                print("All saved details were removed from the Windows keychain.")
            return
        if args.cmd == "new":
            brief_text = ""
            if args.brief:
                brief_file = Path(args.brief).expanduser()
                if not brief_file.is_file():
                    raise SystemExit(f"There is no brief file at {brief_file}")
                brief_text = brief_file.read_text(encoding="utf-8")
                if not brief_text.strip():
                    raise SystemExit("The brief file is empty.")
            question = args.question or _question_from(brief_text)
            if not question:
                raise SystemExit("Give the question, or a --brief file that has a 'Question:' line.")
            base = config_mod.load()
            budget = args.budget if args.budget is not None else float(base["settings"]["default_new_project_budget_usd"])
            chosen = config_mod.scaled(base, budget)
            if args.companies is not None:
                try:
                    chosen = config_mod.with_companies(chosen, args.companies)
                except config_mod.ConfigError as error:
                    raise SystemExit(str(error))
            chosen["settings"]["agents"] = "real" if args.real else "practice"
            root = Runner.create(_base(), args.name, question, chosen, args.decision, args.scope, args.competes, args.day_rate,
                                 brief_text=brief_text)
            print(f"Created {root}\nMoney cap for this project: ${budget:g}. Companies to study: {chosen['limits']['companies_max']}\nNext: discovery run {args.name}")
            return 0
        runner = _runner(args.name)
        if args.cmd in ("run", "resume") and getattr(runner.agents, "needs_browser", False):
            from . import precheck
            precheck.ensure(_base(), float(runner.config["settings"].get("browser_check_minutes", 60)))
        if args.cmd in ("run", "resume"):
            print(f"Finished with status: {runner.run()}")
            _say_status(runner)
        elif args.cmd == "status":
            _say_status(runner)
        elif args.cmd == "stop":
            runner.project.write_text("stop.flag", runner.project.stamp())
            print("Asked to stop. It stops at the end of the current call.")
        elif args.cmd == "log":
            path = runner.project.path("runner.log")
            print("\n".join(path.read_text(encoding="utf-8").splitlines()[-40:]) if path.exists() else "No log yet.")
        elif args.cmd == "clean-up":
            runner.project.clear_temp()
            changelog.build(runner.project)
            print("Done. Half-written files removed and CHANGE_LOG.md rebuilt.")
        elif args.cmd == "answer":
            print(runner.answer(args.item, args.choice, args.comment))
        elif args.cmd == "allow-more":
            print(runner.allow_more(args.limit, args.amount))
    except (AlreadyRunning, DamagedFile, FileExistsError, ValueError, config_mod.ConfigError, workspace.WorkspaceError) as error:
        print(f"Problem: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
