"""Facts and opinions. Every entry goes through these checks, in code, before it is saved."""
from __future__ import annotations

import csv
import hashlib
import io
import re
import secrets
import sqlite3
import threading
from functools import wraps
from datetime import date, datetime

from .guard import IN_PRODUCT, VENDOR_OWNED

from .store import Project

FACT_KINDS = ("observed", "vendor_claim", "user_report")
OPINION_KINDS = ("assumption", "interpretation", "conclusion")
SOURCE_TYPES = (
    "product_site", "pricing", "docs", "help_centre", "changelog", "api_reference", "status_page",
    "app_store", "reviews", "forum", "video_transcript", "job_post", "filing", "web_archive",
    "search_result", "test_log", "owner_provided", "product_demo", "trial_session",
)
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
SENTENCE_BREAK = re.compile(r"[.!?]\s+[A-Z0-9\"']")
MAX_AGE_DAYS = 730  # 24 months


class Rejected(Exception):
    """An entry broke an evidence rule. The message says which one, in plain words."""


def squash(text: str) -> str:
    return " ".join(text.split())


def numbers_in(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUMBER.findall(text)}


def _locked(method):
    """One thing at a time touches the database, even when agents run in different threads."""
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapper


class Evidence:
    def __init__(self, project: Project):
        self.project = project
        project.register_file("evidence.db")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(project.path("evidence.db"), timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            create table if not exists snapshots(id text primary key, address text, source_type text,
                read_at text, sha256 text, path text, provided_by_owner integer);
            create table if not exists facts(id text primary key, kind text, statement text, subject text,
                address text, source_type text, excerpt text, published text, read_at text, snapshot text,
                sha256 text, agent text, pass integer, strength text);
            create table if not exists opinions(id text primary key, kind text, text text, subject text,
                fact_ids text, agent text, pass integer);
            create table if not exists meta(key text primary key, value text);
        """)
        self.db.execute("insert or ignore into meta values('salt', ?)", (secrets.token_hex(16),))
        self.db.commit()
        project.confirm_file("evidence.db")

    @_locked
    def close(self) -> None:
        self.db.close()

    # ---- saved copies -----------------------------------------------------
    @_locked
    def save_snapshot(self, address: str, text: str, source_type: str, provided_by_owner: bool = False,
                      unique: bool = False) -> str:
        """Save a copy of a page. With unique=True (every browser action) the copy always gets its own ID and file:
        an earlier copy, or the picture saved under the same ID, is never overwritten."""
        if not address.strip():
            raise Rejected("A saved page needs an address.")
        if source_type not in SOURCE_TYPES:
            raise Rejected(f"'{source_type}' is not a known source type.")
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        snap_id = "S" + digest[:12]
        if unique:
            base, n = snap_id, 1
            while (self.db.execute("select 1 from snapshots where id=?", (snap_id,)).fetchone()
                   or self.project.path(f"snapshots/{snap_id}.txt").exists()
                   or self.project.path(f"screenshots/{snap_id}.jpg").exists()):
                n += 1
                snap_id = f"{base}-{n}"
        if not self.db.execute("select 1 from snapshots where id=?", (snap_id,)).fetchone():
            path = f"snapshots/{snap_id}.txt"
            self.project.write_bytes(path, data)
            self.db.execute("insert into snapshots values(?,?,?,?,?,?,?)", (
                snap_id, address, source_type, self.project.stamp(), digest, path, int(provided_by_owner)))
            self.db.commit()
        return snap_id

    @_locked
    def vendor_addresses(self) -> list[str]:
        """Addresses of saved pages that a company wrote itself (its site, pricing, docs, help centre, tour...)."""
        marks = ",".join("?" for _ in VENDOR_OWNED)
        rows = self.db.execute(f"select distinct address from snapshots where source_type in ({marks})", tuple(VENDOR_OWNED)).fetchall()
        return [r["address"] for r in rows]

    @_locked
    def _snapshot_text(self, snap_id: str) -> tuple[str, sqlite3.Row]:
        row = self.db.execute("select * from snapshots where id=?", (snap_id,)).fetchone()
        if row is None:
            raise Rejected("There is no saved copy with that ID.")
        path = self.project.path(row["path"])
        if not path.exists():
            raise Rejected("The saved copy is missing from the project folder.")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise Rejected("The saved copy has changed since it was saved (the fingerprint no longer matches).")
        return data.decode("utf-8"), row

    @_locked
    def excerpt_problem(self, snap_id: str, excerpt: str) -> str | None:
        try:
            text, _ = self._snapshot_text(snap_id)
        except Rejected as error:
            return str(error)
        if not squash(excerpt):
            return "The excerpt is empty."
        if squash(excerpt) not in squash(text):
            return "The excerpt is not in the saved copy."
        return None

    # ---- facts ------------------------------------------------------------
    @_locked
    def save_fact(self, *, kind: str, statement: str, subject: str, snapshot: str, excerpt: str,
                  published: str, agent: str, pass_no: int, strength: str = "full_page",
                  source_type: str | None = None) -> str:
        """Save one fact, or raise Rejected with the reason. The address comes from the saved copy."""
        if kind not in FACT_KINDS:
            raise Rejected(f"A fact must be one of: {', '.join(FACT_KINDS)}.")
        if source_type == "model_knowledge":
            raise Rejected("A fact can't rest on the model's own knowledge.")
        if not snapshot:
            raise Rejected("A fact needs a saved copy of its source.")
        if not squash(statement) or len(statement) > 400 or SENTENCE_BREAK.search(statement.strip()):
            raise Rejected("The statement must be one short sentence.")
        if not squash(subject):
            raise Rejected("A fact needs a company or problem it belongs to.")
        _, snap = self._snapshot_text(snapshot)
        if source_type not in (None, snap["source_type"]):
            raise Rejected("The source type does not match the saved copy.")
        if not snap["address"].strip():
            raise Rejected("A fact needs an address.")
        problem = self.excerpt_problem(snapshot, excerpt)
        if problem:
            raise Rejected(problem)
        missing = numbers_in(statement) - numbers_in(excerpt)
        if missing:
            raise Rejected(f"The number {sorted(missing)[0]} is in the statement but not in the excerpt.")
        if strength not in ("full_page", "excerpt_only"):
            raise Rejected("Strength must be full_page or excerpt_only.")
        if kind == "observed" and snap["source_type"] not in IN_PRODUCT:
            raise Rejected("'observed' means you saw it inside a product, tour or trial. Text on a vendor's page is a vendor_claim.")
        if kind == "user_report" and snap["source_type"] in VENDOR_OWNED:
            raise Rejected("A review, summary or quote published by the vendor is a vendor_claim, not a user_report.")
        if snap["source_type"] == "search_result" and strength != "excerpt_only":
            raise Rejected("A fact taken only from a search result must be marked excerpt_only.")
        if published != "unknown":
            try:
                date.fromisoformat(published)
            except ValueError:
                raise Rejected("The publish date must be YYYY-MM-DD, or 'unknown'.") from None
        number = self.db.execute("select count(*) from facts").fetchone()[0] + 1
        fact_id = f"F{number:04d}"
        self.db.execute("insert into facts values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            fact_id, kind, squash(statement), squash(subject), snap["address"], snap["source_type"],
            excerpt, published, self.project.stamp(), snapshot, snap["sha256"], agent, pass_no, strength))
        self.db.commit()
        return fact_id

    @_locked
    def save_opinion(self, *, kind: str, text: str, subject: str, fact_ids: list[str],
                     agent: str, pass_no: int) -> str:
        if kind not in OPINION_KINDS:
            raise Rejected(f"An opinion must be one of: {', '.join(OPINION_KINDS)}.")
        if not squash(text):
            raise Rejected("The text is empty.")
        if kind in ("interpretation", "conclusion"):
            if not fact_ids:
                raise Rejected(f"A {kind} must list the facts it rests on.")
            for fact_id in fact_ids:
                if not self.db.execute("select 1 from facts where id=?", (fact_id,)).fetchone():
                    raise Rejected(f"The {kind} points to a fact that does not exist: {fact_id}.")
        number = self.db.execute("select count(*) from opinions").fetchone()[0] + 1
        opinion_id = f"O{number:04d}"
        self.db.execute("insert into opinions values(?,?,?,?,?,?,?)", (
            opinion_id, kind, squash(text), squash(subject), ",".join(fact_ids), agent, pass_no))
        self.db.commit()
        return opinion_id

    # ---- reading ----------------------------------------------------------
    @_locked
    def fact(self, fact_id: str) -> dict | None:
        row = self.db.execute("select * from facts where id=?", (fact_id,)).fetchone()
        return dict(row) if row else None

    @_locked
    def facts(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("select * from facts order by id")]

    @_locked
    def opinions(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("select * from opinions order by id")]

    def weakness(self, fact: dict) -> list[str]:
        """Reasons this fact can't support a problem on its own."""
        reasons = []
        if fact["strength"] == "excerpt_only":
            reasons.append("excerpt only")
        if fact["published"] == "unknown":
            reasons.append("undated")
        elif (self.project.now().date() - date.fromisoformat(fact["published"])).days > MAX_AGE_DAYS:
            reasons.append("older than 24 months")
        return reasons

    @_locked
    def person_hash(self, username: str) -> str:
        """Salted hash, so people can be counted without storing who they are."""
        salt = self.db.execute("select value from meta where key='salt'").fetchone()[0]
        return hashlib.sha256((salt + username.strip().casefold()).encode()).hexdigest()[:16]

    @_locked
    def audit(self) -> list[str]:
        """Re-check everything saved. Used by tests and by the Checker."""
        problems = []
        for fact in self.facts():
            issue = self.excerpt_problem(fact["snapshot"], fact["excerpt"])
            if issue:
                problems.append(f"{fact['id']}: {issue}")
        for opinion in self.opinions():
            for fact_id in filter(None, opinion["fact_ids"].split(",")):
                if self.fact(fact_id) is None:
                    problems.append(f"{opinion['id']}: missing fact {fact_id}")
        return problems

    @_locked
    def export_csv(self) -> None:
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["type", "id", "kind", "text", "subject", "address", "source_type", "excerpt",
                         "published", "read_at", "saved_copy", "sha256", "agent", "pass", "strength",
                         "rests_on", "weak_because"])
        for f in self.facts():
            writer.writerow(["fact", f["id"], f["kind"], f["statement"], f["subject"], f["address"],
                             f["source_type"], f["excerpt"], f["published"], f["read_at"], f["snapshot"],
                             f["sha256"], f["agent"], f["pass"], f["strength"], "", "; ".join(self.weakness(f))])
        for o in self.opinions():
            writer.writerow(["opinion", o["id"], o["kind"], o["text"], o["subject"], "", "", "", "", "", "",
                             "", o["agent"], o["pass"], "", o["fact_ids"], ""])
        self.project.write_text("evidence.csv", out.getvalue())
