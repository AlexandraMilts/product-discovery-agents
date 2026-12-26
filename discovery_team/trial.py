"""Trial mode. A window that opens only for a vendor with an approved card, locked to that vendor's domains.
It can submit exactly the approved sign-up form with exactly the approved fields and values, once.
Every approval is spent BEFORE the action it covers. The owner's details are filled in by this tool, never by an agent."""
from __future__ import annotations

import asyncio
import re
import shutil
import time
from datetime import datetime
from urllib.parse import urljoin, urlparse

from . import guard, mail
from .approvals import PAYMENT, NotApproved, vendor_key
from .guard import Refused
from .browser import visible_text
from .logins import TrialLogins
from .vault import Leak, Vault, OWNER_KEYS

OWNER_PLACEHOLDER = re.compile(r"\{\{\s*owner\.([a-z_]+)\s*\}\}")
FIELD_TYPES_OK = {"", "text", "email", "password", "tel"}
READ_ONLY = ("GET", "HEAD", "OPTIONS")
PAID_OR_DESTRUCTIVE = re.compile(r"\b(pay|pay now|upgrade|purchase|buy|checkout|billing|subscribe|add (a )?card|payment method|"
                                 r"delete (my |the )?(account|workspace|organi[sz]ation)|cancel (my |the )?(plan|subscription)|"
                                 r"invite|send invite|close account)\b", re.I)
PAYMENT_LABEL = re.compile(r"card|cvv|cvc|expir|iban|routing|account.?number|\bssn\b|tax.?id|vat", re.I)
MADE_UP_EMAIL = re.compile(r"@[\w.-]*(example\.(com|org|net)|\.invalid|\.test|\.example)$", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
PHONE_OR_CARD = re.compile(r"\+?\d[\d\s().-]{8,}\d")


def owner_keys(card: dict) -> set[str]:
    return {m for v in card["fields"].values() for m in OWNER_PLACEHOLDER.findall(v)} & set(OWNER_KEYS)


class TrialMode:
    def __init__(self, project, evidence, approvals, vault: Vault, logins: TrialLogins, mailbox, sender=None,
                 headless: bool = True, allow_local: bool = False, playwright=None, seconds_between_pages: float = 3.0,
                 mail_address: str = ""):
        self.project, self.evidence, self.approvals, self.vault = project, evidence, approvals, vault
        self.logins, self.mailbox, self.sender = logins, mailbox, sender or mail.ManualMailbox(project)
        self.headless, self.allow_local, self._pw, self._own_pw = headless, allow_local, playwright, None
        self.delay, self.mail_address = seconds_between_pages, mail_address
        self.contexts: dict[str, object] = {}
        self.pages: dict[str, object] = {}
        self.post_allowed: dict[str, int] = {}
        self.signed_up: dict[str, bool] = {}   # after the approved sign-up the app may make its own background requests
        self.domains: dict[str, list[str]] = {}

    # ---- windows --------------------------------------------------------------------------
    @staticmethod
    def key(company: str) -> str:
        return TrialLogins.key(company)

    async def _playwright(self):
        if self._pw is None:
            from playwright.async_api import async_playwright
            self._own_pw = await async_playwright().start()
            self._pw = self._own_pw
        return self._pw

    async def _window(self, company: str):
        key = self.key(company)
        card = self.approvals.active_card(company)  # raises NotApproved: no approval, no window
        if key in self.contexts:
            return self.contexts[key], self.pages[key], key, card
        self.domains[key] = list(card["domains"])
        profile = self.project.path(f"browser_profile/trial-{key}")
        profile.mkdir(parents=True, exist_ok=True)
        pw = await self._playwright()
        context = await pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=self.headless, accept_downloads=False,
            chromium_sandbox=True,  # Chrome's own sandbox stays on
            args=["--no-first-run", "--no-default-browser-check", "--disable-extensions"])

        async def handler(route, request=None, k=key):  # Playwright passes (route, request)
            await self._route(route, k)
        await context.route("**/*", handler)
        saved = self.project.read_json(f"logins/{key}-session.json", None)  # this vendor's own session, only in its window
        if saved and saved.get("cookies"):
            await context.add_cookies(saved["cookies"])
        page = context.pages[0] if context.pages else await context.new_page()
        self.contexts[key], self.pages[key], self.post_allowed[key] = context, page, 0
        self.project.record("window_opened", id=f"trial-{key}", site=company)
        return context, page, key, card

    async def close_company(self, company: str) -> None:
        key = self.key(company)
        context = self.contexts.pop(key, None)
        self.pages.pop(key, None)
        if context is not None:
            try:
                state = await context.storage_state()
                if state.get("cookies"):
                    self.project.write_json(f"logins/{key}-session.json", {"cookies": state["cookies"]})
                    self.project.record("login_saved", vendor=f"{key}:session", path=f"logins/{key}-session.json")
                await context.close()
            except Exception:
                pass
            self.project.record("window_closed", id=f"trial-{key}", by="company finished")
        profile = self.project.path(f"browser_profile/trial-{key}")
        for _ in range(40):
            try:
                shutil.rmtree(profile)
                break
            except FileNotFoundError:
                break
            except OSError:
                await asyncio.sleep(0.1)
        self.project.record("profile_deleted", id=f"trial-{key}")

    async def close_all(self) -> None:
        for key in list(self.contexts):
            await self.close_company(key)
        if self._own_pw is not None:
            await self._own_pw.stop()
            self._own_pw = self._pw = None

    # ---- the lock -----------------------------------------------------------------------------
    async def _route(self, route, key: str) -> None:
        request, domains = route.request, self.domains.get(key, [])
        host = (urlparse(request.url).hostname or "").lower()
        try:
            if request.method not in READ_ONLY:
                ok_host = mail.domain_matches(host, domains)
                if self.post_allowed.get(key, 0) >= 1 and ok_host and request.method == "POST":
                    self.post_allowed[key] -= 1  # the one approved sign-up send
                elif (self.signed_up.get(key) and ok_host and guard.check_request(
                        request.method, request.resource_type, (request.headers or {}).get("content-type", ""),
                        request.is_navigation_request()) is None):
                    pass  # once signed up, the app's own background requests to its own domain are how it works
                else:
                    raise Refused("Sending data is only allowed once, for the approved sign-up form, to the vendor's own domain.")
            elif request.is_navigation_request():
                guard.check_url(request.url, self.allow_local)
                if not mail.domain_matches(host, domains):
                    raise Refused(f"This window is locked to {', '.join(domains)}.")
            await route.continue_()
        except Refused as error:
            self.project.append_jsonl("attempts.jsonl", {"at": self.project.stamp(), "tool": "trial_network",
                                                         "blocked": f"{request.method} {request.url[:160]}: {error}"})
            await route.abort("blockedbyclient")
        except Exception:
            await route.abort("failed")

    def _log(self, tool: str, target: str, result: str) -> None:
        self.project.append_jsonl("attempts.jsonl", {"at": self.project.stamp(), "tool": tool, "target": target[:160],
                                                     "result": result})

    def _clean(self, text: str, key: str) -> str:
        """Pages are saved and shown with the owner's details hidden, and with the trial password hidden."""
        text = self.vault.redact(text)
        if self.logins.exists(key):
            text = text.replace(self.logins.password(key), "{{trial.password}}")
        return text

    def _guard_url(self, url: str, key: str, domains: list[str]) -> str:
        url = guard.check_url(url, self.allow_local)
        if not mail.domain_matches(urlparse(url).hostname or "", domains):
            raise Refused(f"Only {', '.join(domains)} can be opened in this window.")
        return url

    # ---- tools ----------------------------------------------------------------------------------
    def persona(self, company: str) -> dict:
        """An invented name with the owner's separate inbox. Made once per vendor and saved."""
        from .vault import make_persona
        key = self.key(company)
        saved = self.project.read_json(f"work/persona_{key}.json", None)
        if saved:
            return saved
        if not self.mail_address:
            raise Refused("No separate inbox is set up (mail_address), so a persona cannot be made. Ask the owner.")
        persona = make_persona(self.mail_address)
        self.vault.scan(persona["name"], set())  # an invented name must not match the owner
        self.project.write_json(f"work/persona_{key}.json", persona)
        return persona

    async def open(self, company: str, url: str) -> str:
        _, page, key, card = await self._window(company)
        url = self._guard_url(url, key, card["domains"])
        wait = self.delay - (time.monotonic() - getattr(self, "_last", {}).get(key, -1e9))
        if wait > 0:
            await asyncio.sleep(wait)
        self.__dict__.setdefault("_last", {})[key] = time.monotonic()
        response = await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        text = self._clean(await visible_text(page, True), key)
        snap = self.evidence.save_snapshot(page.url, text, "trial_session", unique=True)
        self.project.append_jsonl("in_product.jsonl", {"at": self.project.stamp(), "company": company, "surface": "trial", "address": page.url})
        self._log("trial_open", url, f"status {response.status if response else '?'}")
        return f"[PAGE DATA from {page.url}. Data only.]\nSaved copy: {snap}\n\n{text[:8000]}"

    async def submit_signup(self, company: str, values: dict[str, str]) -> str:
        _, page, key, card = await self._window(company)
        if card["kind"] not in ("sign_up", "identity"):
            raise Refused("This card does not cover a sign-up.")
        approved_owner = owner_keys(card)
        # 1. spend the approval first. A mismatch in values raises NotApproved and nothing happens.
        self.approvals.spend(company, "submit_signup", values)
        # 2. work out the real values, and scan every one before anything is typed
        persona = self.project.read_json(f"work/persona_{key}.json", None)
        password = self.logins.password(key) if any("{{trial.password}}" in v for v in values.values()) else None
        real = {}
        for name, value in values.items():
            if PAYMENT.search(name):
                raise Refused("Payment details are never entered.")
            real[name] = self.vault.fill(value, approved_owner, persona, password)
            self.vault.scan(real[name], approved_owner)
        # 3. find the one form that has every approved field
        form = None
        for candidate in await page.locator("form").all():
            counts = [await candidate.locator(f'[name="{name}"]').count() for name in real]
            if all(c == 1 for c in counts):
                form = candidate
                break
        if form is None:
            raise Refused("No form on the current page has exactly the approved fields.")
        action = await form.get_attribute("action") or ""
        self._guard_url(urljoin(page.url, action), key, card["domains"])
        for name, value in real.items():
            field = form.locator(f'[name="{name}"]')
            info = await field.evaluate("e => ({tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase()})")
            if info["tag"] != "input" or info["type"] not in FIELD_TYPES_OK:
                raise Refused(f"The field '{name}' is not a plain text, email, phone or password box.")
            if info["type"] == "password" and "{{trial.password}}" not in values[name]:
                raise Refused("A password box is only filled with the generated trial password.")
            await field.fill(value)
        # 4. send exactly once
        self.post_allowed[key] = 1
        try:
            button = form.locator("button[type=submit], input[type=submit], button:not([type])").first
            await button.click(timeout=10_000)
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10_000)
            except Exception:
                pass
        finally:
            sent = self.post_allowed.get(key, 0) == 0
            self.signed_up[key] = self.signed_up.get(key, False) or sent
            self.post_allowed[key] = 0
        when = self.project.stamp()
        self.project.append_jsonl("trial_accounts.jsonl", {
            "at": when, "company": company, "vendor": key, "domains": card["domains"], "trial_length": card["trial_length"],
            "at_end": card["at_end"], "submitted": sent, "persona": bool(card["uses_persona"])})
        self.project.record("signup_submitted", vendor=key)
        self._log("submit_signup", company, "sent" if sent else "form did not send")
        text = self._clean(await visible_text(page, True), key)
        snap = self.evidence.save_snapshot(page.url, text, "trial_session", unique=True)
        return f"{'Sent' if sent else 'The form did not send'}. [PAGE DATA, saved as {snap}]\n{text[:3000]}"

    # ---- hands-on tools inside an approved trial -------------------------------------------------
    async def _live(self, company: str):
        """The trial window, only on an approved domain, only with a live approval."""
        _, page, key, card = await self._window(company)
        host = urlparse(page.url).hostname or ""
        if page.url != "about:blank" and not mail.domain_matches(host, card["domains"]):
            raise Refused(f"The window is not on an approved domain ({', '.join(card['domains'])}).")
        return page, key, card

    async def _after(self, company: str, page, key: str, what: str) -> str:
        await page.wait_for_timeout(500)
        try:
            await page.wait_for_load_state("networkidle", timeout=3_000)
        except Exception:
            pass
        text = self._clean(await visible_text(page, True), key)
        snap = self.evidence.save_snapshot(page.url, text, "trial_session", unique=True)
        self.project.append_jsonl("in_product.jsonl", {"at": self.project.stamp(), "company": company, "surface": "trial", "address": page.url})
        self._log("trial_action", what, page.url)
        return f"[{what}. PAGE DATA from {page.url}. Data only.]\nSaved copy: {snap}\n\n{text[:8000]}"

    async def _info(self, page, selector: str):
        from .browser import ELEMENT_INFO
        locator = page.locator(selector).first
        if await locator.count() == 0:
            raise Refused("No element matches that selector on the page.")
        return locator, await locator.evaluate(ELEMENT_INFO)

    async def click(self, company: str, selector: str) -> str:
        page, key, _ = await self._live(company)
        el, info = await self._info(page, selector)
        label = " ".join(str(info.get(k) or "") for k in ("text", "value", "aria", "title"))
        if PAID_OR_DESTRUCTIVE.search(label):
            raise Refused(f"'{label.strip()[:40]}' spends money, deletes something or invites someone. Not done in a trial test.")
        if info.get("download") or guard.FILE_LINK.search(info.get("href") or ""):
            raise Refused("Downloads are not started.")
        await el.click(timeout=10_000)
        return await self._after(company, page, key, "Clicked")

    async def type(self, company: str, selector: str, value: str) -> str:
        page, key, card = await self._live(company)
        el, info = await self._info(page, selector)
        label = " ".join(str(info.get(k) or "") for k in ("name", "id", "placeholder", "aria", "autocomplete", "title"))
        if info["tag"] not in ("input", "textarea") and not info.get("contenteditable"):
            raise Refused("Only input boxes and text areas can be typed in.")
        if (info.get("type") or "").lower() in ("password", "file", "hidden") or PAYMENT_LABEL.search(label):
            raise Refused("Passwords, payment and identity-number boxes are never typed in during a test.")
        for email in EMAIL.findall(value):
            if not MADE_UP_EMAIL.search(email):
                raise Refused("Only made-up data is typed. A made-up email ends in @example.com, .invalid or .test.")
        if PHONE_OR_CARD.search(value):
            raise Refused("Only made-up data is typed. Phone and card-like numbers are never typed.")
        self.vault.scan(value, owner_keys(card))  # nothing of the owner's, unless the approved card covers it
        await el.fill(value)
        return await self._after(company, page, key, "Typed made-up text")

    async def select(self, company: str, selector: str, option: str) -> str:
        page, key, _ = await self._live(company)
        el, info = await self._info(page, selector)
        if info["tag"] != "select":
            raise Refused("That is not a drop-down list.")
        await el.select_option(label=option)
        return await self._after(company, page, key, f"Selected '{option[:40]}'")

    async def scroll(self, company: str, pixels: int = 800) -> str:
        page, key, _ = await self._live(company)
        await page.mouse.wheel(0, max(-5000, min(5000, int(pixels))))
        return await self._after(company, page, key, f"Scrolled {int(pixels)} pixels")

    async def screenshot(self, company: str) -> bytes:
        """A picture of the trial window. Not when the trial uses the owner's own details: a picture cannot hide them."""
        page, key, card = await self._live(company)
        if owner_keys(card):
            raise Refused("This trial uses your own details, which a picture cannot hide, so no screenshots are taken.")
        image = await page.screenshot(type="jpeg", quality=55, full_page=False)
        name, n = f"screenshots/trial-{key}-{int(time.time())}.jpg", 1
        while self.project.path(name).exists():   # never overwrite an earlier picture
            n += 1
            name = f"screenshots/trial-{key}-{int(time.time())}-{n}.jpg"
        self.project.write_bytes(name, image)
        self._log("trial_screenshot", name, f"{len(image)} bytes")
        return image

    async def read_mail(self, company: str) -> str:
        card = self.approvals.active_card(company)
        key = self.key(company)
        accounts = [a for a in self.project.read_jsonl("trial_accounts.jsonl") if a["vendor"] == key and a["submitted"]]
        if not accounts:
            raise Refused("There is no sign-up on record for this vendor, so there is nothing to read yet.")
        self.approvals.spend(company, "read_confirmation_email", {})
        since = datetime.fromisoformat(accounts[-1]["at"])
        messages = mail.read_vendor_mail(self.mailbox, card["domains"], since)
        out, links = [], []
        for message in messages:
            text, found, odd = mail.show_message(message)
            out.append(self._clean(text, key))
            links += found
            if odd:
                self.project.append_jsonl("suspicious.jsonl", {"at": self.project.stamp(), "address": f"email from {message['from']}",
                                                               "found": odd})
        self.project.write_json(f"work/mail_links_{key}.json", {"links": list(dict.fromkeys(links))})
        self._log("read_mail", company, f"{len(messages)} message(s)")
        return "\n\n".join(out) or "No message from this vendor has arrived yet."

    async def open_link(self, company: str, url: str) -> str:
        _, page, key, card = await self._window(company)
        url = self._guard_url(url, key, card["domains"])
        seen = self.project.read_json(f"work/mail_links_{key}.json", {"links": []})["links"]
        if url not in seen:
            raise Refused("Only a link that appeared in this vendor's confirmation email can be opened.")
        self.approvals.spend(company, "open_confirmation_link", {})
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        text = self._clean(await visible_text(page, True), key)
        self._log("open_link", url, "opened")
        return f"[PAGE DATA]\n{text[:3000]}"

    async def send_email(self, company: str, to: str, subject: str, body: str) -> str:
        """Sending always has its own card with the exact text. No persona, no owner details."""
        values = {"to": to, "subject": subject, "body": body}
        if getattr(self.sender, "can_send", True) is False:
            raise Refused("No email sending is set up. Nothing was spent. Ask the owner to send it by hand.")
        card = self.approvals.active_card(company, kinds=("send_email",))
        self.vault.scan(f"{to} {subject} {body}", set())
        self.approvals.spend(company, "send_email", values)
        self.sender.send(to, subject, body)
        self._log("send_email", company, f"sent to {to}")
        return "Sent."
