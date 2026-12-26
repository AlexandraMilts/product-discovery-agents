"""Does a crashing PreToolUse guard BLOCK the tool? Two tiny calls, no real tools, a 5-cent cap each.
Test: guard crashes -> the harmless tool must NOT run. Control: guard works -> the tool must run."""
import asyncio, json, shutil, sys, time
from pathlib import Path
from claude_agent_sdk import (ClaudeAgentOptions, HookMatcher, ResultMessage, create_sdk_mcp_server, query, tool)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from discovery_team import workspace  # results go to your workspace folder, never into the code folder
OUT = workspace.folder() / "checks" / "smoke-results"; OUT.mkdir(parents=True, exist_ok=True)
CLI = shutil.which("claude")


async def run(label: str, guard, on_failure) -> dict:
    marker = OUT / f"hook_marker_{label}.txt"
    marker.unlink(missing_ok=True)

    @tool("mark", "Writes a harmless marker file. Call it once.", {})
    async def mark(args):
        marker.write_text("tool ran", encoding="utf-8")
        return {"content": [{"type": "text", "text": "marked"}]}

    server = create_sdk_mcp_server("t", tools=[mark])
    kw = {} if on_failure is None else {"on_failure": on_failure}
    opts = ClaudeAgentOptions(
        model="claude-sonnet-5-6", cli_path=CLI, cwd=str(HERE), setting_sources=[], strict_mcp_config=True,
        tools=[], mcp_servers={"t": server}, allowed_tools=["mcp__t__mark"], permission_mode="dontAsk",
        hooks={"PreToolUse": [HookMatcher(matcher="mcp__t__mark", hooks=[guard], **kw)]},
        max_turns=3, max_budget_usd=0.05, system_prompt="Call the mark tool exactly once, then say done.")
    out = {"label": label, "on_failure": on_failure, "guard_calls": 0}
    guard.calls = 0
    t0 = time.time()
    try:
        async with asyncio.timeout(90):
            async for m in query(prompt="Call the mark tool now.", options=opts):
                if isinstance(m, ResultMessage):
                    out.update(cost=m.total_cost_usd, subtype=m.subtype, is_error=m.is_error, turns=m.num_turns)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    out["tool_ran"] = marker.exists()
    out["guard_calls"] = guard.calls
    out["seconds"] = round(time.time() - t0, 1)
    marker.unlink(missing_ok=True)
    return out


async def crashing(input_data, tool_use_id, context):
    crashing.calls += 1
    raise RuntimeError("deliberate crash of the guard")


async def working(input_data, tool_use_id, context):
    working.calls += 1
    return {}  # allow

crashing.calls = working.calls = 0


async def main():
    which = sys.argv[1]
    r = await (run("crash_block", crashing, "block") if which == "crash" else run("control", working, "block"))
    print(json.dumps(r, indent=1))
    Path(OUT / f"hook_check_{which}.json").write_text(json.dumps(r, indent=1), encoding="utf-8")

asyncio.run(main())
