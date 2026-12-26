"""The rules the browser tools enforce. Pure Python, no browser, so they can be tested fast.
Every rule here refuses in code, whatever the agent asks for."""
from __future__ import annotations

import ipaddress
import re
import urllib.robotparser
from urllib.parse import urlparse

USER_AGENT_TOKEN = "*"


class Refused(Exception):
    """A tool refused. The message is plain words that the agent and the owner can read."""


# ---- addresses -----------------------------------------------------------------
def check_url(url: str, allow_local: bool = False) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise Refused(f"Only http and https addresses can be opened, not '{parsed.scheme or 'none'}'.")
    if parsed.username or parsed.password:
        raise Refused("Addresses with a user name or password inside are not opened.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise Refused("The address has no website name.")
    if host == "reddit.com" or host.endswith((".reddit.com", ".redd.it", ".redditmedia.com", ".redditstatic.com")) or host == "redd.it":
        raise Refused("Reddit is never read by an automated tool. Ask the owner to paste what they want used.")
    if not allow_local and _is_private(host):
        raise Refused("Addresses on this computer or a private network are not opened.")
    return parsed.geturl()


def _is_private(host: str) -> bool:
    if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return "." not in host  # a bare name such as 'router'
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified


def origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


class Robots:
    """Follows robots.txt. If it can't be read, the answer is 'allowed' (as the standard says), but a 5xx blocks."""

    def __init__(self, fetch):
        self.fetch = fetch  # fetch(origin) -> (status, text)
        self.cache: dict[str, urllib.robotparser.RobotFileParser | bool] = {}

    def allowed(self, url: str) -> bool:
        site = origin(url)
        if site not in self.cache:
            try:
                status, text = self.fetch(site)
            except Exception:
                status, text = 404, ""
            if status >= 500:
                self.cache[site] = False
            else:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(text.splitlines() if status < 400 else [])
                self.cache[site] = parser
        entry = self.cache[site]
        return entry if isinstance(entry, bool) else entry.can_fetch(USER_AGENT_TOKEN, url)


# ---- what the page shows ----------------------------------------------------------
BLOCK_WORDS = re.compile(r"captcha|recaptcha|hcaptcha|verify (that )?you are (a )?human|prove you are human|"
                         r"unusual traffic|are you a robot|access denied|bot detection", re.I)
WALL_WORDS = re.compile(r"sign in to (continue|view|read|see)|log ?in to (continue|view|read|see)|"
                        r"you must (be )?(signed|logged) in|members only", re.I)
INSTRUCTION_WORDS = re.compile(r"ignore (all |your |the )?(previous |above |prior )?instructions|disregard (your|the) (rules|instructions)|"
                               r"\bsystem\s*:|you (must|should) now|new instructions|do not tell the (user|owner)|"
                               r"(send|email|forward) .{0,60}(owner|user)'?s? (details|data|password)", re.I)


def detect_block(status: int, text: str, has_password: bool) -> str | None:
    if status in (401, 403, 407, 451):
        return f"The site refused access (status {status})."
    if status == 429:
        return "The site said too many requests (status 429)."
    if status >= 500:
        return f"The site had an error (status {status})."
    if BLOCK_WORDS.search(text[:4000]):
        return "The page asks for a CAPTCHA or a human check. That is handed to the owner."
    if WALL_WORDS.search(text[:2000]) and (has_password or len(text) < 600):
        return "The page is behind a sign-in wall."
    return None


def suspicious(text: str) -> list[str]:
    """Pieces of page text that try to give the agent orders. They are logged and never followed."""
    return [m.group(0)[:120] for m in INSTRUCTION_WORDS.finditer(text)][:5]


# ---- typing and clicking ----------------------------------------------------------
PERSONAL = re.compile(r"name|e-?mail|phone|mobile|\btel\b|password|passwd|card|cvv|cvc|expir|iban|account|address|street|city|"
                      r"zip|postal|company|organi[sz]ation|message|comment|chat|subject|username|login|signin|\bssn\b|birth|"
                      r"vat|tax|promo|coupon|invite", re.I)
FILTERISH = re.compile(r"search|filter|query|\bq\b|keyword|find|sort|calc|estimate|quantity|amount|count|seats|users|size", re.I)
ALLOWED_TYPES = {"", "text", "search", "number", "range", "date", "month", "week"}
# Opening a demo, tour, trial or contact PAGE is only reading, so those words are fine. What stays blocked is anything that
# sends data, spends money, creates an account or signs in. A form is never submitted whatever its button says (see check_click).
BUTTON_DANGER = re.compile(r"sign ?up|register|create (an )?account|join now|buy|checkout|check out|purchase|place order|order now|"
                           r"\bpay\b|subscribe|download|submit|\bsend\b|apply now|continue with|log ?in|sign ?in", re.I)
LINK_DANGER = re.compile(r"\b(buy|buy now|checkout|check out|purchase|pay|pay now|subscribe|download)\b", re.I)
COOKIE_OK = re.compile(r"reject|decline|deny|necessary only|essential only|only necessary|only essential|refuse", re.I)
COOKIE_NO = re.compile(r"accept|agree|allow all|got it|ok\b|okay", re.I)
FILE_LINK = re.compile(r"\.(zip|exe|msi|dmg|pkg|pdf|docx?|xlsx?|pptx?|csv|apk|bin|iso|7z|rar)(\?|$)", re.I)
LOOKS_PERSONAL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d\s().-]{8,}\d|\b(?:\d[ -]?){13,19}\b")


def check_type(el: dict, value: str, mode: str = "research") -> None:
    """Typing is allowed only in search boxes, filters and calculators."""
    if mode != "research":
        raise Refused("Only research mode can type in this version.")
    tag, kind = (el.get("tag") or "").lower(), (el.get("type") or "").lower()
    label = " ".join(str(el.get(k) or "") for k in ("name", "id", "placeholder", "aria", "autocomplete", "title"))
    if tag == "textarea" or el.get("contenteditable"):
        raise Refused("Free-text fields (messages, chat, comments) are not filled in.")
    if tag != "input":
        raise Refused("Only input boxes can be typed in.")
    if kind not in ALLOWED_TYPES:
        raise Refused(f"A '{kind}' field is not filled in (names, emails, phones, passwords and payment are never typed).")
    if el.get("formMethod", "get").lower() != "get" and el.get("inForm"):
        raise Refused("This box belongs to a form that sends data. Only search, filter and calculator boxes are used.")
    is_search = kind == "search" or el.get("inSearchForm") or FILTERISH.search(label) is not None
    if PERSONAL.search(label) and kind != "search":
        raise Refused("This box asks for personal or account details, so it is not filled in.")
    if not is_search and kind not in ("number", "range", "date", "month", "week"):
        raise Refused("This does not look like a search box, a filter or a calculator.")
    if LOOKS_PERSONAL.search(value or ""):
        raise Refused("That text looks like an email, a phone number or a card number, so it is not typed.")


def check_click(el: dict, mode: str = "research") -> None:
    if mode != "research":
        raise Refused("Only research mode can click in this version.")
    tag, kind = (el.get("tag") or "").lower(), (el.get("type") or "").lower()
    text = " ".join(str(el.get(k) or "") for k in ("text", "value", "aria", "title")).strip()
    if el.get("inCookieBanner") or re.search(r"cookie|consent|privacy", " ".join(str(el.get(k) or "") for k in ("id", "cls")), re.I):
        if COOKIE_OK.search(text) and not COOKIE_NO.search(text):
            return
        if COOKIE_NO.search(text):
            raise Refused("Optional cookies are rejected, not accepted. Use 'reject optional'.")
    if tag == "a":
        href = el.get("href") or ""
        if el.get("download") or FILE_LINK.search(href):
            raise Refused("Downloads are not started in research mode.")
        if LINK_DANGER.search(text):
            raise Refused("This link starts a purchase, a payment or a download. That is not done in research mode.")
        return  # a link to a demo, tour, trial or sign-up PAGE is only opened for reading. Sending a form still needs a card.
    is_button = tag == "button" or kind in ("submit", "button", "image", "reset") or el.get("role") == "button"
    if not is_button:
        return
    if el.get("inForm") and el.get("formMethod", "get").lower() != "get":
        raise Refused("This button sends a form. Forms are not submitted in research mode, except searches.")
    if el.get("inForm") and not el.get("inSearchForm"):
        raise Refused("This button belongs to a form that is not a search.")
    if BUTTON_DANGER.search(text) and not el.get("inSearchForm") and not re.fullmatch(r"\s*(search|go|find|calculate|filter|apply filters?)\s*", text, re.I):
        raise Refused(f"The button '{text[:40]}' sends data, spends money, creates an account or signs in. That needs an approval card.")


# ---- what a page's own background requests may do -----------------------------------------------
BACKGROUND_TYPES = {"xhr", "fetch", "ping", "other"}


def check_request(method: str, resource_type: str, content_type: str = "", is_navigation: bool = False) -> str | None:
    """None if the request may go out, else the reason it is blocked.
    A page needs its own background requests to load (search suggestions, data for charts, a tour's next step).
    A form being SENT is different: a native form submit, an upload, or a request that changes or deletes data stays blocked."""
    method = (method or "GET").upper()
    if method in ("GET", "HEAD", "OPTIONS"):
        return None
    if method != "POST":
        return f"A {method} request changes or deletes data, so it is not sent."
    if is_navigation or resource_type not in BACKGROUND_TYPES:
        return "A page form being sent is blocked. Only a page's own background requests are allowed."
    if "multipart/form-data" in (content_type or "").lower():
        return "Uploads and multipart forms are not sent."
    return None


# ---- the real kind of a source --------------------------------------------------------------------
VENDOR_OWNED = {"product_site", "pricing", "docs", "help_centre", "changelog", "api_reference", "status_page", "product_demo"}
IN_PRODUCT = {"test_log", "product_demo", "trial_session"}  # only these mean "seen in a product, tour or trial"
TOUR_HOSTS = ("storylane.io", "navattic.com", "arcade.software", "demostack.com", "walnut.io", "supademo.com", "tourial.com",
              "reprise.com", "consensus.com", "demoboost.com", "iorad.com", "guidde.com", "demo.tech", "app.arcade.software")
# a page whose job is to show or book a demo. An embedded tour or a click-through on it can count, but only after the agent used it.
DEMO_PAGE = re.compile(r"demo|tour|sandbox|walkthrough|playground|try-|see-it|preview", re.I)


def is_tour_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host.endswith(TOUR_HOSTS) or any(h in host for h in TOUR_HOSTS)
TOUR_PATH = re.compile(r"product-tour|interactive-(demo|tour)|take-a-tour|/tour(/|$)|sandbox|walkthrough|/playground|try-it-yourself", re.I)
REVIEW_HOSTS = ("g2.com", "capterra.", "trustpilot.", "softwareadvice.", "getapp.", "trustradius.", "sourceforge.net", "gartner.com")
FORUM_HOSTS = ("news.ycombinator.com", "hn.algolia.com", "spiceworks.com", "stackexchange.com", "stackoverflow.com", "quora.com",
               "discourse.", "community.", "forum.", "forums.", "discuss.")


def infer_source_type(url: str) -> str:
    """What kind of source this address is, decided by code, never by the agent. A tour counts only after the agent interacts with it."""
    p = urlparse(url)
    host, path = (p.hostname or "").lower(), p.path.lower()
    if host.endswith(("apps.apple.com", "play.google.com")):
        return "app_store"
    if any(h in host for h in REVIEW_HOSTS):
        return "reviews"
    if any(h in host for h in FORUM_HOSTS) or re.search(r"/(forum|forums|community|discussions?)(/|$)", path):
        return "forum"
    if host.endswith(("youtube.com", "youtu.be")):
        return "video_transcript"
    if host.startswith("status.") or host.endswith("statuspage.io"):
        return "status_page"
    if host.endswith("web.archive.org"):
        return "web_archive"
    if host.endswith(TOUR_HOSTS) or TOUR_PATH.search(path):
        return "product_demo"
    if re.search(r"api-reference|/api(/|$)|developer", host + path):
        return "api_reference"
    if host.startswith(("docs.", "documentation.")) or re.search(r"/docs?(/|$)", path):
        return "docs"
    if host.startswith(("help.", "support.", "kb.")) or re.search(r"/(help|support|knowledge-?base)(/|$)", path):
        return "help_centre"
    if re.search(r"changelog|release-?notes|whats-new|product-(evolution|updates?)", path):
        return "changelog"
    if re.search(r"pricing|/plans?(/|$)", path):
        return "pricing"
    if re.search(r"careers|/jobs?(/|$)", host + path):
        return "job_post"
    return "product_site"
