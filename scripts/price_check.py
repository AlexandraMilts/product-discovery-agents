"""The price and sign-in check. One tiny call per model: no tools, one turn, a hard cap of 5 cents.
Uses the Claude Code that is already installed and already signed in. Signs in to nothing, stores nothing."""
import asyncio, json, os, shutil, sys, time
from pathlib import Path
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, AssistantMessage, TextBlock, query

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery_team import workspace  # results go to your workspace folder, never into the code folder
OUT = workspace.folder() / "checks" / "smoke-results"; OUT.mkdir(parents=True, exist_ok=True)
CAP = 0.05
CLI = shutil.which("claude")


async def one(model: str) -> dict:
    opts = ClaudeAgentOptions(
        model=model, cli_path=CLI, cwd=str(Path(__file__).resolve().parents[1] / "scripts"),
        setting_sources=[], strict_mcp_config=True, tools=[], allowed_tools=[],
        permission_mode="dontAsk", max_turns=1, max_budget_usd=CAP,
        system_prompt="Reply with exactly one word.")
    out = {"model": model, "text": "", "result": None}
    start = time.time()
    try:
        async with asyncio.timeout(90):
            async for m in query(prompt="Say: ok", options=opts):
                if isinstance(m, AssistantMessage):
                    out["text"] += "".join(b.text for b in m.content if isinstance(b, TextBlock))
                if isinstance(m, ResultMessage):
                    out["result"] = {k: getattr(m, k) for k in ("subtype", "is_error", "stop_reason", "terminal_reason",
                                     "api_error_status", "total_cost_usd", "num_turns", "model_usage", "errors")}
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    out["seconds"] = round(time.time() - start, 1)
    return out


async def main():
    print("cli:", CLI, "| ANTHROPIC_API_KEY set:", bool(os.environ.get("ANTHROPIC_API_KEY")))
    results = []
    for model in sys.argv[1:]:
        r = await one(model); results.append(r)
        print(json.dumps(r, indent=1, default=str)[:2500], flush=True)
        if r.get("error") or not r["result"] or r["result"]["is_error"]:
            print("STOP: first problem found, not calling the next model."); break
    Path(OUT / "price_check_result.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")

asyncio.run(main())
