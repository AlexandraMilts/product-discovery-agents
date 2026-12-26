"""The owner's identity, the trial passwords and the invented persona.

The owner's details live in the operating system's keychain, outside the project folder. No prompt, log or agent ever
contains them. Agents write placeholders such as {{owner.name}}; a tool fills them in after an approval."""
from __future__ import annotations

import re
import secrets
import string

SERVICE = "product-research-owner"
OWNER_KEYS = ("name", "email", "phone", "company", "job_title", "address")
PLACEHOLDER = re.compile(r"\{\{\s*(owner|persona|trial)\.([a-z_]+)\s*\}\}")


class Leak(Exception):
    """Text that contains one of the owner's details without an approval."""


class MemoryBackend:
    """For tests only. Nothing is written anywhere."""

    def __init__(self):
        self.data: dict[tuple[str, str], str] = {}

    def get(self, service, key):
        return self.data.get((service, key))

    def set(self, service, key, value):
        self.data[(service, key)] = value

    def delete(self, service, key):
        self.data.pop((service, key), None)


class KeychainBackend:
    """Windows Credential Manager through the keyring library."""

    def __init__(self):
        import keyring
        self.keyring = keyring

    def get(self, service, key):
        return self.keyring.get_password(service, key)

    def set(self, service, key, value):
        self.keyring.set_password(service, key, value)

    def delete(self, service, key):
        try:
            self.keyring.delete_password(service, key)
        except self.keyring.errors.PasswordDeleteError:
            pass


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _squash(text: str) -> str:
    return " ".join(text.casefold().split())


class Vault:
    def __init__(self, backend=None):
        self.backend = backend or KeychainBackend()

    # ---- set up by the owner, never by an agent --------------------------------------
    def set(self, key: str, value: str) -> None:
        if key not in OWNER_KEYS:
            raise ValueError(f"Unknown detail '{key}'. Allowed: {', '.join(OWNER_KEYS)}.")
        if not value.strip():
            raise ValueError("The value is empty.")
        self.backend.set(SERVICE, key, value.strip())

    def forget(self) -> None:
        for key in OWNER_KEYS:
            self.backend.delete(SERVICE, key)

    def keys_present(self) -> list[str]:
        return [k for k in OWNER_KEYS if self.backend.get(SERVICE, k)]

    def _values(self) -> dict[str, str]:
        return {k: v for k in OWNER_KEYS if (v := self.backend.get(SERVICE, k))}

    # ---- used by the tools ----------------------------------------------------------------
    def fill(self, text: str, approved: set[str], persona: dict | None = None, trial_password: str | None = None) -> str:
        """Replace placeholders. An owner detail is filled in only if its key was approved."""
        values = self._values()

        def repl(match):
            kind, key = match.group(1), match.group(2)
            if kind == "owner":
                if key not in approved:
                    raise Leak(f"The owner's '{key}' was not approved for this action.")
                if key not in values:
                    raise Leak(f"The owner's '{key}' has not been set up.")
                return values[key]
            if kind == "persona":
                if not persona or key not in persona:
                    raise Leak(f"There is no persona '{key}'.")
                return persona[key]
            if trial_password is None or key != "password":
                raise Leak("There is no trial value for that.")
            return trial_password
        return PLACEHOLDER.sub(repl, text)

    def scan(self, text: str, approved: set[str]) -> None:
        """Block text that contains an owner detail that was not approved. Checked on everything typed or sent."""
        values = self._values()
        flat = _squash(text)
        for key in approved:  # an approved detail may be in the text, so take it out before looking for the rest
            if key in values:
                flat = flat.replace(_squash(values[key]), " ")
        digits = _digits(flat)
        for key, value in values.items():
            if key in approved:
                continue
            probe = _squash(value)
            if probe and probe in flat:
                raise Leak(f"The text contains the owner's {key}.")
            if key == "phone" and len(_digits(value)) >= 7 and _digits(value)[-9:] in digits:
                raise Leak("The text contains the owner's phone number.")
            if key == "name":  # first and last name on their own are details too (when long enough to mean something)
                for part in probe.split():
                    if len(part) >= 4 and re.search(rf"\b{re.escape(part)}\b", flat):
                        raise Leak("The text contains part of the owner's name.")

    def redact(self, text: str) -> str:
        """Hide every owner detail, for pages that are saved."""
        values = self._values()
        for key, value in sorted(values.items(), key=lambda kv: -len(kv[1])):  # longest first: the email before the name in it
            text = re.sub(re.escape(value), f"{{{{owner.{key}}}}}", text, flags=re.I)
        for part in values.get("name", "").split():
            if len(part) >= 4:
                text = re.sub(rf"\b{re.escape(part)}\b", "{{owner.name}}", text, flags=re.I)
        return text

    def shows_owner(self, display_text: str) -> bool:
        """For the inbox check: does a name shown by the mailbox reveal the owner?"""
        try:
            self.scan(display_text, set())
        except Leak:
            return True
        return False


# ---- persona ---------------------------------------------------------------------------
FIRST = ["Maren", "Tavish", "Elowen", "Corvin", "Isolde", "Brannoch", "Perrin", "Linnea", "Oswin", "Calla"]
LAST = ["Oakhollow", "Thistlewick", "Marrowgate", "Pennyfeather", "Larkspur", "Ashgrove", "Wrenfield", "Quillon"]


def make_persona(inbox_address: str, seed: int | None = None) -> dict:
    """An invented name with the owner's separate inbox. No phone. Never a credential claim.
    The card tells the owner to search the name first; that search is a manual check."""
    rng = secrets.SystemRandom() if seed is None else __import__("random").Random(seed)
    first, last = rng.choice(FIRST), rng.choice(LAST)
    return {"name": f"{first} {last}", "first_name": first, "last_name": last, "email": inbox_address}


def new_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "!#$%*+-=?@_"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value) \
                and any(c in "!#$%*+-=?@_" for c in value):
            return value
