"""Four real PRO calls on MADE-UP facts in a throwaway folder. No internet, no browser. Cap 15 cents per call."""
import json, shutil, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from discovery_team import config as C, workspace
from discovery_team.agents import CallSpec
from discovery_team.evidence import Evidence
from discovery_team.real_pros import ProRunner
from discovery_team.store import Project

OUT = workspace.folder() / "checks" / "smoke-results"; OUT.mkdir(parents=True, exist_ok=True)
root = workspace.folder() / "checks" / "smoke-scratch" / "_prosmoke"
shutil.rmtree(root, ignore_errors=True); (root / "work").mkdir(parents=True)
project = Project(root); ev = Evidence(project)
PAGES = [("https://forum-a.invalid/t1", "forum", "user_report", "2026-06-01", "I lose my files every time I sync. Third time this month.", "I lose my files every time I sync", "A user says sync loses their files."),
         ("https://forum-b.invalid/t2", "forum", "user_report", "2026-05-01", "Sync keeps deleting my work, I am so tired of it.", "Sync keeps deleting my work", "A user says sync deletes their work."),
         ("https://blog-c.invalid/t3", "reviews", "user_report", "2026-04-10", "We stopped using it because sync destroyed our folder.", "sync destroyed our folder", "A team says sync destroyed their folder."),
         ("https://acme.invalid/features", "product_site", "vendor_claim", "2026-05-01", "Acme Sync: safe two-way sync with version history on the Pro plan.", "safe two-way sync with version history", "Acme says its Pro plan has safe two-way sync with version history.")]
ids = []
for addr, st, kind, pub, text, exc, stmt in PAGES:
    snap = ev.save_snapshot(addr, text, st)
    ids.append(ev.save_fact(kind=kind, statement=stmt, subject="Acme", snapshot=snap, excerpt=exc, published=pub, agent="smoke", pass_no=1))
brief = "Question: why do people stop using the file-sync tool Acme, and what could we build instead? (Made-up test data.) Day rate: not given."
def spec(step, **inp):
    return CallSpec(role="solution_pro" if step in ("solutions", "solution_check") else "problem_pro", step=step, model="claude-sonnet-5-6",
                    cap_usd=0.15, max_turns=2, timeout_s=120, input=inp, evidence=ev, brief=brief, project=project)
total, runner = 0.0, ProRunner(shutil.which("claude"))
out = {}
for step, inp in [("problem_list", {"candidates": ["files lost during sync"]}), ("pp_feedback", {}), ]:
    r = runner.run(spec(step, **inp)); total += r.cost_usd or 0; out[step] = r.output
    print(step, "cost", r.cost_usd, "failed" if r.output.get("failed") else "ok", flush=True)
problems = out["problem_list"].get("problems", [])
for step, inp in [("solutions", {"problems": problems}), ("report_problems", {"name": "problems", "material": {"problems": problems}})]:
    r = runner.run(spec(step, **inp)); total += r.cost_usd or 0; out[step] = r.output
    print(step, "cost", r.cost_usd, "failed" if r.output.get("failed") else "ok", flush=True)
print("TOTAL", round(total, 4))
(OUT / "pro_smoke_result.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
ev.close()
