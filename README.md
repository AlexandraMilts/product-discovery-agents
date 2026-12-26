# product-discovery-agents

AI agents that help a team do **product discovery** on any product or industry: study the competition, listen to customers, frame the problems worth solving, and lay out solution options. Every claim is tied to a saved page, and **a human reviews every stage** and decides what happens next.

> Status: a working prototype. Read [What has and hasn't been tested](#what-has-and-hasnt-been-tested) before relying on its output.

## The flow

You write a short brief: the question, the decision it feeds, and what to look at. Then:

1. **Competitor research.** A scout finds companies that fit the brief. One researcher per company then studies it from public pages: product pages, pricing, help centre, changelog, and product tours that need no sign-up. It can click, scroll and read the screen (text plus a screenshot).
2. **Customer research.** A second researcher looks for what real users say, in public reviews and forums.
3. **Problem framing.** A *Problem PRO* turns the saved evidence into a short list of customer problems, each tied to its facts and marked high, medium or low. It may ask the researchers for more evidence. Code checks that every problem points at real facts.
4. **Solution options.** A *Solution PRO* proposes options for the problems, checked the same way.
5. **Reports.** Plain reports for competitors, customers, problems and solutions, each citing fact IDs you can trace to the saved page.
6. **You review each stage.** The run pauses after every stage. You read the work and answer: `approve`, `send_back "your comment"` (once per report), or `end`. The agents propose priorities; **you** decide whether to accept them, send them back with a comment, or stop.

Optional, **off by default**: a hands-on tester that, with an approval card per vendor, uses a free trial and records what it saw. An independent *Checker* review is also built but off.

Every fact is labelled by where it really came from: `vendor_claim` (a company's own pages, including its review summaries), `user_report` (people who do not work for the vendor), or `observed` (seen inside a product, tour or trial).

## How it works

- A plain-Python **runner** is a saved state machine. It survives crashes and resumes where it stopped.
- The AI agents run through the Claude Agent SDK: one fresh call per step, never resumed, each with its own turn, time and money limits.
- **Hard rules are enforced in code**, not in prompts: a guard checks every URL, click and keystroke before it happens.
- An **evidence store** (SQLite) holds saved pages (fingerprinted), facts and opinions. A fact is rejected unless its excerpt is really on the saved page.
- A **budget** tracks every call. Money is set aside before a call and settled after; a missing or zero cost is charged in full. When a pot is empty the run stops and says so.
- Real browsing uses your installed **Chrome** in a **visible window** with a brand-new private profile inside your workspace, never your own profile, with Chrome's sandbox on.

## Safety rules (enforced in code, covered by tests)

- Nothing is paid, signed up for, sent, or submitted for you without an **approval card**: single-use, tied to the exact values, expiring after 24 hours.
- No forms are submitted and no accounts created during discovery. A page's own background requests work; real form sends, uploads and edits are blocked.
- It never solves CAPTCHAs, never gets around paywalls, blocks or trial limits, and respects `robots.txt`.
- It never reads Reddit by any automated route and never touches other customers' data.
- Your identity is stored only in the OS keychain. Agents see placeholders, and every outgoing page and message is checked for leaks. A made-up persona is for self-serve sign-up forms only and is never used with a person.
- The API key is typed at a hidden prompt and kept in the OS keychain, never in a file, log or commit.
- **No paid discovery run starts** unless a free browser check has just passed in a visible Chrome window.
- A hard money cap per project, a lower cap per call, and a stop after repeated failures.
- Your data lives **outside** this code folder (see below), and a commit-time scan blocks keys and words from your private list.

## What has and hasn't been tested

**Tested with free automated tests (579 tests, no internet and no paid calls needed; the slower crash-safety tests are separate).** The runner, crash recovery, budget, evidence rules, every safety guard, the browser (real Chrome against a local fake website: settled pictures, visible-only text, a picture and saved copy per action, pop-ups), the limits of the customer researcher, the approval cards, the trial tooling, and the commit scan. A practice mode with fake agents runs the whole flow end to end for free.

**Tested on real products, in small runs:**
- Competitor and customer research with the real AI researchers on a few real company sites: pages were read, facts saved with excerpts that matched the pages, and the rules held.
- The visible browser on real public sites: opening pages, clicking tabs, scrolling, and clicking through a vendor's no-form interactive product tour.
- The AI reading text that exists only in a screenshot, and choosing a button from the list of clickable items (one small paid call on a local test page).
- Clicking through a real vendor's tour by hand-written script (no AI) with the new picture and text rules: the step 6 and step 8 screens were saved with the right text.

**Not yet tested on real products:**
- **Web search** inside a real discovery run. It is switched on, but no real run has used it yet.
- **Problem framing, solution options and report writing on real evidence.** The two PROs have been run for real only on invented facts; no real project has reached those stages.
- **A complete real run** from brief to final reports, and the review stops with real material.
- **Hands-on trials** (sign-ups, confirmation emails). Built and tested only against the local fake site, and never used on any real service.
- The **`close_popup` tool**. It is tested only on made-up pop-ups. On the one real pop-up met so far, its Close button was outside the window, so the tool could not click it (a keyboard press got past it in a hand-run check, not in the tool). The AI has never used the tool.
- The **customer researcher's limits** (reviews, forums and app stores only, never the company's own site) and the memory of an unlisted forum's kind: tested on local pages only. A look-alike site whose address does not hold the company's name is not caught.
- **Pictures and text on a busy real page:** a page that sits still for half a second and then changes can be taken as settled, and text under a pop-up that sits inside a frame is not marked as covered.
- The **Checker**, which is off.

**Known weak spots:** customer evidence from the open web was thin and old in the first real run, and review sites often refuse automated readers (the tool respects that and records the gap). Report quality has not been measured: the tests prove the rules hold, not that the findings are good.

## Run it

Requirements: Windows, Python 3.11 or later, Google Chrome, and (for real runs) an Anthropic API key.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 1. Choose where YOUR data lives. It must be outside this folder.
.\discovery workspace set D:\my-discovery-data

# 2. Try it for free with practice agents (no AI, no cost) on the example brief
.\discovery new demo --brief examples\pottery-studio-scheduling.md
.\discovery run demo
.\discovery status demo           # says what waits for you
.\discovery answer demo 0 approve # answer each stop; run again
```

For a real discovery run (this costs money):

```powershell
.\discovery key set               # type your API key at the hidden prompt
.\discovery check-browser         # free; opens Chrome on a public page. Must pass before paid work
.\discovery new my-project --brief D:\my-discovery-data\briefs\my-brief.md --real --budget 10 --companies 2
.\discovery run my-project
```

`--budget` and `--companies` (1 to 10) are set per project. More in [HOW_TO_USE.md](HOW_TO_USE.md). Limits and settings are in `config.toml`, which only gives the starting values: a copy is saved into each project when it is created, and every real call, key check and browser check reads that copy.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests --ignore=tests/test_kill.py -q   # about 5 minutes, free
.\.venv\Scripts\python.exe -m pytest tests\test_kill.py -q                    # crash-safety tests, much slower
```

## Contributing from a fresh clone

Run `.\.venv\Scripts\python.exe scripts\install_git_hooks.py` once. It installs local hooks that scan every commit for keys, tokens and any word listed in `<workspace>\private_words.txt`.

## Also not finished

- Windows only so far (the keychain, the launcher and the paths). Other systems are untested.
- The names of the saved keychain entries still start with `product-research` on purpose, so a key you already saved keeps working. They can be renamed later with a one-time move.
- No license has been chosen yet.
