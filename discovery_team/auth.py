"""The owner's personal Anthropic API key.

The key lives only in the Windows keychain. It is typed at a hidden prompt (`discovery key set`), never passed through chat, a file,
a log or a command line. It is handed to each agent call as an environment variable of that one call only.
Without a key the run refuses to start a real call: it never falls back to a Claude sign-in that someone else pays for."""
from __future__ import annotations

import re

SERVICE = "product-research-anthropic"
NAME = "api_key"
KEY_SHAPE = re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,400}$")
ALLOWED_SOURCES = {"ANTHROPIC_API_KEY"}  # what the SDK reports when a call was made with the key we gave it


class AuthProblem(Exception):
    """The run must stop: the key is missing, or a call would be billed to something other than the owner's key."""


class ToolsMissing(Exception):
    """The run must stop: the AI was not given the tools this job needs (web search, or the browser tools)."""


def backend():
    from .vault import KeychainBackend
    return KeychainBackend()


def mode(config: dict) -> str:
    return config.get("settings", {}).get("auth", "api_key")


def looks_like_a_key(value: str) -> bool:
    return bool(KEY_SHAPE.match(value or ""))


def save(value: str, store=None) -> None:
    value = (value or "").strip()
    if not looks_like_a_key(value):
        raise AuthProblem("That does not look like an Anthropic API key (it should start with sk-ant-). Nothing was saved.")
    (store or backend()).set(SERVICE, NAME, value)


def forget(store=None) -> None:
    (store or backend()).delete(SERVICE, NAME)


def is_saved(store=None) -> bool:
    return bool((store or backend()).get(SERVICE, NAME))


def sdk_env(config: dict, store=None) -> dict:
    """The environment for one call. Raises, and holds no money, when the key is missing."""
    if mode(config) != "api_key":
        return {}
    value = (store or backend()).get(SERVICE, NAME)
    if not value:
        raise AuthProblem("No API key is saved. Run `.\\discovery key set` in your own terminal and paste it at the hidden prompt. "
                          "Nothing was started and nothing was spent.")
    return {"ANTHROPIC_API_KEY": value}


def check_first_message(message, config: dict) -> None:
    """Every call opens with a message saying where its credential came from. Anything else than our key: stop."""
    if mode(config) != "api_key" or getattr(message, "subtype", None) != "init":
        return
    source = (getattr(message, "data", None) or {}).get("apiKeySource")
    if source not in ALLOWED_SOURCES:
        raise AuthProblem(f"A call was about to use '{source}' instead of your API key, so it was stopped. "
                          "Nothing was billed to a work account by this project.")


def check_tools(message, expected: list[str]) -> None:
    """Every call's first message lists the tools the AI really has. If web search or a browser tool is missing, stop at once,
    before the model does any work. An unreadable list counts as missing."""
    if getattr(message, "subtype", None) != "init":
        return
    data = getattr(message, "data", None) or {}
    have = data.get("tools")
    if not isinstance(have, list):
        raise ToolsMissing("The AI's first message did not list its tools, so the run was stopped before it did any work.")
    names = {t if isinstance(t, str) else str(t.get("name", "")) for t in have}
    missing = [t for t in expected if t not in names]
    if missing:
        raise ToolsMissing("The AI is missing tools it needs: " + ", ".join(missing) +
                           ". The run was stopped before it did any work.")
