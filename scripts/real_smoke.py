"""One real researcher call against the LOCAL test pages. Cap 40 cents, 12 turns, 2 minutes."""
import json, shutil, sys, threading
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from discovery_team import config as C, workspace
from discovery_team.agents import CallSpec
from discovery_team.evidence import Evidence
from discovery_team.limits import Counters
from discovery_team.real_agents import RealResearchers
from discovery_team.store import Project
from testworld.server import TestWorld

role = sys.argv[1] if len(sys.argv) > 1 else "competitor_researcher"
step = sys.argv[2] if len(sys.argv) > 2 else "pass1"
company = sys.argv[3] if len(sys.argv) > 3 else ""
root = workspace.folder() / "checks" / "smoke-scratch" / "_smoke"
shutil.rmtree(root, ignore_errors=True); root.mkdir(parents=True)
project = Project(root); ev = Evidence(project); cfg = C.load()
counters = Counters(project, cfg["limits"])
with TestWorld() as w:
    brief = (f"Question: what does the planning tool Brightloaf cost, and what does it do?\n"
             f"Its only public site is {w.origin}/ (pages: /pricing, /docs, /changelog). Research only Brightloaf; "
             f"do not use web search.")
    spec = CallSpec(role=role, step=step, model="claude-sonnet-5-6", cap_usd=0.40, max_turns=12, timeout_s=120,
                    input={"pass": 1, "company": company}, evidence=ev, brief=brief, project=project, counters=counters)
    result = RealResearchers(headless=True, allow_local=True).run(spec)
    out = {"cost_usd": result.cost_usd, "stop": result.stop_reason, "output": result.output,
           "facts": [(f["id"], f["kind"], f["statement"]) for f in ev.facts()], "audit_problems": ev.audit(),
           "posts_to_server": w.posts, "pages_requested": [h[2] for h in w.hits]}
    print(json.dumps(out, indent=1, default=str))
ev.close()
leftover = [p.name for p in (root / "browser_profile").glob("*")] if (root / "browser_profile").exists() else []
print("browser profile folders left:", leftover)
