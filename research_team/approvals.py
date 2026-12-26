"""Approval cards. Agents can queue a card. Only the owner can answer one."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field

from .limits import Counters
from .store import Project

SIGN_UP_ACTIONS = ("submit_signup", "read_confirmation_email", "open_confirmation_link")
ACTIONS = {"sign_up": SIGN_UP_ACTIONS, "send_email": ("send_email",), "identity": SIGN_UP_ACTIONS}
PAYMENT = re.compile(r"card.?(number|no\b)|credit|debit|cvv|cvc|iban|payment|billing|sort.?code", re.I)
PHONE = re.compile(r"phone|mobile|telephone|\btel\b", re.I)
OWNER_DETAIL = re.compile(r"\{\{\s*owner\.", re.I)


class CardRefused(Exception):
    """The card breaks a hard rule, so the owner is never asked."""


class NotApproved(Exception):
    pass


class Card(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    company: str = Field(min_length=1)
    kind: str
    what: str = Field(min_length=1)
    why: str = Field(min_length=1)
    gaps: list[str] = Field(min_length=1)
    actions: list[str] = Field(min_length=1)
    domains: list[str] = Field(min_length=1)
    fields: dict[str, str]
    uses_persona: bool
    needs_payment_details: bool
    terms_snapshot: str
    terms_excerpt: str = Field(min_length=1)
    terms_bans: list[str]
    trial_length: str = Field(min_length=1)
    at_end: str = Field(min_length=1)


def vendor_key(name: str) -> str:
    return " ".join(name.casefold().split())


def card_hash(card: dict) -> str:
    return hashlib.sha256(json.dumps(card, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Approvals:
    FILE = "approvals.jsonl"

    def __init__(self, project: Project, counters: Counters, evidence, hours: float):
        self.project, self.counters, self.evidence, self.hours = project, counters, evidence, hours

    def _entries(self) -> dict[str, dict]:
        entries: dict[str, dict] = {}
        for row in self.project.read_jsonl(self.FILE):
            if row.get("event") == "card":
                entries[row["id"]] = {"id": row["id"], "card": row["card"], "decision": None, "used": []}
            elif row.get("id") in entries:
                entry = entries[row["id"]]
                if row["event"] == "decision" and entry["decision"] is None:
                    entry["decision"] = row
                elif row["event"] == "used":
                    entry["used"].append(row["action"])
        return entries

    # ---- agent side -------------------------------------------------------
    def request(self, card: Card) -> str:
        """Queue a card. Asking for the same thing twice returns the first card."""
        data = card.model_dump()
        entries = self._entries()
        for entry in entries.values():
            if entry["card"] == data:
                return entry["id"]
        self._check_rules(card, entries)
        self.counters.use("approval_cards_per_company", vendor_key(card.company))
        card_id = f"A{len(entries) + 1:03d}"
        self.project.append_jsonl(self.FILE, {
            "event": "card", "id": card_id, "card": data, "hash": card_hash(data), "at": self.project.stamp()})
        return card_id

    def _check_rules(self, card: Card, entries: dict) -> None:
        if card.kind not in ACTIONS:
            raise CardRefused(f"Unknown kind of card: {card.kind}")
        if not set(card.actions) <= set(ACTIONS[card.kind]) or len(set(card.actions)) != len(card.actions):
            raise CardRefused("The card lists an action that this kind of card can't cover.")
        if card.needs_payment_details or any(PAYMENT.search(name) for name in card.fields):
            raise CardRefused("Payment details are never entered.")
        if card.uses_persona and card.kind == "send_email":
            raise CardRefused("A persona is never used with a person.")
        if card.uses_persona and any(PHONE.search(name) for name in card.fields):
            raise CardRefused("A phone number is never invented.")
        has_owner_detail = any(OWNER_DETAIL.search(value) for value in card.fields.values())
        if has_owner_detail != (card.kind == "identity"):
            raise CardRefused("The owner's details need an identity card, and only an identity card.")
        if card.kind == "identity" and card.uses_persona:
            raise CardRefused("A card can't mix a persona with the owner's details.")
        if card.kind == "send_email" and not {"to", "subject", "body"} <= set(card.fields):
            raise CardRefused("An email card must show the exact address, subject and text.")
        vendor = vendor_key(card.company)
        for entry in entries.values():
            same = vendor_key(entry["card"]["company"]) == vendor
            decision = entry["decision"]
            if same and entry["card"]["kind"] == "identity" and decision and decision["answer"] != "yes" \
                    and card.uses_persona:
                raise CardRefused("The owner said no to sharing details here. A persona is not used instead.")
        problem = self.evidence.excerpt_problem(card.terms_snapshot, card.terms_excerpt)
        if problem:
            raise CardRefused(f"The vendor's terms were not read properly: {problem}")

    # ---- owner side (called by the runner only) ---------------------------
    def waiting(self) -> list[dict]:
        return [e for e in self._entries().values() if e["decision"] is None]

    def answered(self, card_id: str) -> str | None:
        """The answer already given to this card ('yes' or 'no'), or None."""
        entry = self._entries().get(card_id)
        return entry["decision"]["answer"] if entry and entry["decision"] else None

    def decide(self, card_id: str, answer: str) -> str:
        """Answers: yes, no, override. A card with a ban in the terms needs 'override'."""
        entry = self._entries().get(card_id)
        if entry is None or entry["decision"] is not None:
            raise NotApproved("This card does not exist or was already answered.")
        override = answer == "override"
        final = "yes" if answer in ("yes", "override") else "no"
        if entry["card"]["terms_bans"] and final == "yes" and not override:
            final = "no"
        self.project.append_jsonl(self.FILE, {
            "event": "decision", "id": card_id, "hash": card_hash(entry["card"]), "answer": final,
            "override": override and final == "yes", "at": self.project.stamp()})
        return final

    # ---- tool side --------------------------------------------------------
    def spend(self, company: str, action: str, values: dict[str, str]) -> dict:
        """Use up an approval for exactly one action. Saved before the action happens."""
        reasons = []
        for entry in self._entries().values():
            card, decision = entry["card"], entry["decision"]
            if vendor_key(card["company"]) != vendor_key(company) or action not in card["actions"]:
                continue
            expected = card["fields"] if action in ("submit_signup", "send_email") else {}
            if decision is None or decision["answer"] != "yes":
                reasons.append("the owner has not said yes")
            elif decision["hash"] != card_hash(card):
                reasons.append("the card changed after it was approved")
            elif self.project.now() >= datetime.fromisoformat(decision["at"]) + timedelta(hours=self.hours):
                reasons.append("the approval has expired")
            elif action in entry["used"]:
                reasons.append("the approval was already used")
            elif values != expected:
                reasons.append("the values are not the ones the owner approved")
            else:
                self.project.append_jsonl(self.FILE, {
                    "event": "used", "id": entry["id"], "action": action, "at": self.project.stamp()})
                return entry
        raise NotApproved("Blocked: " + ("; ".join(reasons) or "there is no approval for this") + ".")

    def active_card(self, company: str, kinds=("sign_up", "identity")) -> dict:
        """The approved, unexpired, unchanged card for this vendor. Looking does not use it up."""
        reasons = []
        for entry in self._entries().values():
            card, decision = entry["card"], entry["decision"]
            if vendor_key(card["company"]) != vendor_key(company) or card["kind"] not in kinds:
                continue
            if decision is None or decision["answer"] != "yes":
                reasons.append("the owner has not said yes")
            elif decision["hash"] != card_hash(card):
                reasons.append("the card changed after it was approved")
            elif self.project.now() >= datetime.fromisoformat(decision["at"]) + timedelta(hours=self.hours):
                reasons.append("the approval has expired")
            else:
                return card
        raise NotApproved("Blocked: " + ("; ".join(reasons) or "there is no approval for this vendor") + ".")

    def approved_companies(self) -> set[str]:
        return {vendor_key(e["card"]["company"]) for e in self._entries().values()
                if e["decision"] and e["decision"]["answer"] == "yes"}
