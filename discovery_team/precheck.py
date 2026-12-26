"""The free browser check. No paid discovery run starts unless it has just passed.

It opens a VISIBLE Chrome window (a new private profile, never the owner's), loads a real public page, clicks a link,
scrolls, re-reads the page without reloading, and gets a picture of the window back. It makes no AI call and costs nothing.
Result: checks/browser_check.json. A check that ran headless, or has gone stale, does not count."""
from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_URL = "https://en.wikipedia.org/wiki/Lighthouse"
DEFAULT_CLICK = '#mw-content-text p a[href*="/wiki/"]:not([href*="#"]):not([href*="/wiki/Special"]):not([href*="/wiki/File"]):not([href*="/wiki/Help"])'
FILE = "checks/browser_check.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def stale_reason(base: Path, minutes: float, now: datetime | None = None) -> str | None:
    """None if a good check is recent enough. Otherwise why paid work may not start."""
    path = Path(base) / FILE
    if not path.exists():
        return "The free browser check has not been run. Run: discovery check-browser"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        at = datetime.fromisoformat(data["at"])
    except (ValueError, KeyError, OSError):
        return "The browser check file is unreadable. Run: discovery check-browser"
    if not data.get("passed") or data.get("headless") is not False:
        return "The last browser check did not pass in a visible window. Run: discovery check-browser"
    age = ((now or _now()) - at).total_seconds() / 60
    if age > minutes or age < -1:
        return f"The last browser check passed {age:.0f} minutes ago (the limit is {minutes:g}). Run: discovery check-browser"
    return None


async def _run(base: Path, url: str, click_selector: str, pause: float, allow_local: bool, say) -> dict:
    from .browser import BrowserSession
    from .evidence import Evidence
    from .store import Project
    work = Path(base) / "checks" / f"run-{_now():%Y%m%d-%H%M%S}"
    work.mkdir(parents=True, exist_ok=True)
    project = Project(work)
    evidence = Evidence(project)
    steps: list[dict] = []
    result = {"passed": False, "at": _now().isoformat(timespec="seconds"), "headless": None, "start_url": url, "end_url": "",
              "screenshot_bytes": 0, "steps": steps, "error": ""}

    def step(name: str, ok: bool, detail: str = "") -> None:
        steps.append({"step": name, "ok": ok, "detail": detail[:200]})
        say(f"  {'ok   ' if ok else 'FAIL '} {name}{': ' + detail if detail else ''}")
        if not ok:
            raise AssertionError(f"{name}: {detail}")

    session = BrowserSession(project, evidence, {"seconds_between_pages": 0, "respect_robots": True},
                             {}, None, headless=False, allow_local=allow_local)
    try:
        page = await session.open_page("check", url)
        step("open a real page", page.ok and page.total_chars > 200, f"{page.url} ({page.total_chars} characters)")
        _, window, _ = await session._window("check")
        agent = await window.evaluate("navigator.userAgent")
        result["headless"] = "HeadlessChrome" in agent
        step("the window is visible (not headless)", result["headless"] is False, "Chrome opened with a real window")
        command = await session.command_line("check")
        step("Chrome's sandbox is on (it was NOT started with --no-sandbox)",
             bool(command) and "--user-data-dir" in command and "--no-sandbox" not in command,
             "Chrome's own command line has no --no-sandbox" if command else "Chrome's command line could not be read")
        await asyncio.sleep(pause)
        clicked = await session.click("check", click_selector)
        step("click a link", clicked.ok and clicked.url != page.url, f"now on {clicked.url}")
        result["end_url"] = clicked.url
        await asyncio.sleep(pause)
        scrolled = await session.scroll("check", 900)
        step("scroll", scrolled.ok and scrolled.url == clicked.url, "scrolled on the same page")
        await asyncio.sleep(pause)
        again = await session.view_page("check")
        step("read the current page again without reloading", again.ok and again.url == clicked.url and again.total_chars > 200,
             f"{again.total_chars} characters")
        step("a picture of the window comes back", scrolled.image[:2] == b"\xff\xd8" and len(scrolled.image) > 3000,
             f"{len(scrolled.image)} bytes")
        result["screenshot_bytes"] = len(scrolled.image)
        await asyncio.sleep(pause)
        result["passed"] = True
    except Exception as error:  # a failed check is a failed check, with the reason kept
        result["error"] = f"{type(error).__name__}: {error}"[:300]
    finally:
        await session.close_all()
        evidence.close()
        shutil.rmtree(work, ignore_errors=True)
    return result


def run_check(base: Path, url: str = DEFAULT_URL, click_selector: str = DEFAULT_CLICK, pause: float = 2.5,
              allow_local: bool = False, say=print) -> dict:
    base = Path(base)
    (base / "checks").mkdir(parents=True, exist_ok=True)
    result = asyncio.run(_run(base, url, click_selector, pause, allow_local, say))
    (base / FILE).write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def ensure(base: Path, minutes: float, say=print, **kwargs) -> None:
    """Run the check if the last good one is stale. Raises if it fails."""
    if stale_reason(base, minutes) is None:
        return
    say("Running the free browser check (a Chrome window will open; it costs nothing):")
    result = run_check(base, say=say, **kwargs)
    if not result["passed"]:
        raise SystemExit(f"The browser check FAILED, so no paid discovery run will start. {result['error']}")
