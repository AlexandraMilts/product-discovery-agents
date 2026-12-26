# How to use it

Open PowerShell in the code folder. Every command starts with `.\discovery`.

## 0. Once: choose where your data lives

```powershell
.\discovery workspace set D:\my-discovery-data
```

The folder must be **outside** the code folder. It gets `briefs\`, `projects\` and `checks\`. Everything the tool saves goes there; nothing else is written in the code folder. The choice is remembered in `local.toml`, which git ignores. `.\discovery workspace show` tells you the current folder.

## 1. Start a project

Write a brief (see `examples\` for one) and start from it:

```powershell
.\discovery new my-test --brief D:\my-discovery-data\briefs\my-brief.md
```

The whole file is used as the brief, exactly as written. Or give just a question: `.\discovery new my-test "Is there room for a new tool in this market?"` with optional `--decision "..."`, `--scope "..."`, `--competes`, `--day-rate "800 EUR"`.

`--budget 25` sets the money cap in USD, and `--companies 2` sets how many companies this project studies (1 to 10). A new project gets the defaults from `config.toml` unless you set them; after that the project keeps its own saved copy, and changing `config.toml` does not change it. Add `--real` to use the real researchers; they spend real money. Without `--real` the run uses free practice agents (their "cost" is pretend).

Names use small letters, numbers and dashes.

## 2. Run it

```powershell
.\discovery run my-test
```

It runs until it needs you, hits a limit, or finishes, then shows its status.

## 3. Answer what waits for you

`.\discovery status my-test` lists what waits for you, each with a number.

```powershell
.\discovery answer my-test 0 yes          # a yes/no question
.\discovery answer my-test 0 approve      # after you have read a stage's work
.\discovery answer my-test 0 end          # end the project
```

At the three **report stops**, read the reports in `projects\my-test\reports\` and answer `approve`, `send_back "your comment"` (once per report), or `end`. Then `.\discovery run my-test` again.

## 4. Other commands

| Command | What it does |
|---|---|
| `status NAME` | Where it is, money spent, what waits for you, what was seen in the product itself |
| `stop NAME` | Stops safely at the end of the current call |
| `resume NAME` | Carries on after a stop |
| `log NAME` | The last lines of the run log |
| `clean-up NAME` | Removes half-written files and rebuilds `CHANGE_LOG.md` |
| `allow-more NAME LIMIT AMOUNT` | Raises one limit. Only you can do this. It is logged |
| `check-browser` | Free. Opens a visible Chrome window on a public page, clicks, scrolls, takes a picture |
| `key set / status / forget` | Your API key, kept in the Windows keychain (typed at a hidden prompt) |
| `identity set KEY / list / forget` | Your own details, kept in the keychain (only for approved sign-ups) |

If a run stops at a limit, `status` says what is missing and why. Nothing is retried on its own.

## 5. What is in a project folder

`projects\my-test\` holds `brief.md`, `reports\`, `evidence.csv`, `CHANGE_LOG.md`, `budget.json` (every call and its cost), `runner.log`, `approvals.jsonl`, `snapshots\` (every saved page) and `screenshots\`.

## 6. Real runs

**API key.** Real runs use your own Anthropic API key. Save it once, in your own terminal, never in chat or a file:

```powershell
.\discovery key set
```

**Visible browser.** Real runs open a visible Chrome window with a new private profile inside the project folder, never your own profile. `visible_browser = false` in `config.toml` hides it.

**Free check first.** No paid call starts unless this has passed in the last 60 minutes (`browser_check_minutes`); `run` does it for you when it is stale:

```powershell
.\discovery check-browser
```

**What the researchers can do:** read a page as it is now (text and a picture, without reloading), click buttons and tabs from a list they are given, type in search boxes, choose from lists, scroll, click through product tours (also inside frames), open demo, tour and trial pages, and use web search (researchers only). A page's own background requests work.
**What they cannot:** send any form, create an account, sign in, pay, download, upload, or type personal details. Those need an approval card.

**Cost.** Every page tool returns a small picture, which adds tokens to each call. Watch the first calls' cost.

**Labels.** `observed` means seen inside a product, tour or trial. Text on a vendor's own pages, its review summaries and its testimonials are `vendor_claim`. `user_report` is only for pages the vendor does not own. Source types are decided from the address by code.

## 7. Hands-on testing, email and your identity (off by default)

Nothing here can touch a real service until you turn on `hands_on_enabled` in `config.toml` **and** answer an approval card.

1. After the competitor and customer passes, the researcher may ask for access it needs. Each ask is a **card** showing the company, the exact fields and values, persona or not, the vendor's terms, trial length and what happens at the end.
2. Answer each card: `.\discovery answer NAME ITEM yes` (or `no`). A card whose terms ban it needs `override`.
3. Only approved vendors get a hands-on test. The tester can sign up, read that vendor's confirmation email and open its link, each once. Inside an approved trial it can also click, type made-up text, choose and scroll, on the approved domains only.
4. Sending an email needs its own card with the exact text. A persona never writes to a person.
5. Your details are filled in by the tool, only on an identity card you approved. A persona is an invented name with your separate inbox (`mail_address` in `config.toml`).
6. Trial logins are one file per vendor and are deleted at close down.

## 8. Run the tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests --ignore=tests/test_kill.py -q
.\.venv\Scripts\python.exe -m pytest tests\test_kill.py -q   # crash-safety tests, slow
```
