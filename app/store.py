"""SQLite store for visit data, with an append-only event log."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from app.models import EvidenceUnit, ProbeCandidate


class InvalidTransition(Exception):
    """A visit status change that the lifecycle does not allow."""


VISIT_STATUSES = ("in_progress", "assessing", "draft", "signed", "released")
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "in_progress": {"assessing"},
    "assessing": {"draft", "in_progress"},
    "draft": {"signed"},
    "signed": {"released"},
    "released": set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS location (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address TEXT,
    google_place_id TEXT,
    brand TEXT,
    standards_version TEXT
);
CREATE TABLE IF NOT EXISTS visit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    location_id INTEGER NOT NULL REFERENCES location(id),
    consultant_name TEXT NOT NULL,
    visit_date TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL DEFAULT 'in_progress',
    standards_version TEXT,
    prompt_versions TEXT NOT NULL DEFAULT '{}',
    model_ids TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS evidence_unit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL,
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    type TEXT NOT NULL,
    text TEXT NOT NULL,
    zone TEXT NOT NULL,
    hedge_flags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE (visit_id, id)
);
CREATE TABLE IF NOT EXISTS checklist_answer (
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    standard_id TEXT NOT NULL,
    answer TEXT NOT NULL CHECK (answer IN ('Y', 'N', 'NA')),
    PRIMARY KEY (visit_id, standard_id)
);
CREATE TABLE IF NOT EXISTS probe (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    evidence_unit_id TEXT NOT NULL,
    standard_id TEXT,
    question TEXT NOT NULL,
    options TEXT NOT NULL,
    decision_impact TEXT,
    answer TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    answered_at TEXT
);
CREATE TABLE IF NOT EXISTS finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    status TEXT NOT NULL,
    standard_id TEXT,
    severity_proposed TEXT,
    severity_final TEXT,
    evidence TEXT NOT NULL DEFAULT '[]',
    ai_reasoning TEXT,
    verify_on_site INTEGER NOT NULL DEFAULT 0,
    consultant_decision TEXT,
    decision_reason TEXT,
    decision_bulk INTEGER NOT NULL DEFAULT 0,
    deadline TEXT,
    action_text TEXT
);
CREATE TABLE IF NOT EXISTS review_snapshot (
    visit_id INTEGER PRIMARY KEY REFERENCES visit(id),
    snapshot TEXT NOT NULL,
    saved_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_theme (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    theme TEXT NOT NULL,
    review_ids TEXT NOT NULL,
    mention_count INTEGER NOT NULL,
    category TEXT
);
CREATE TABLE IF NOT EXISTS link (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER NOT NULL REFERENCES visit(id),
    theme_index INTEGER,
    finding_id INTEGER,
    category TEXT,
    link_type TEXT NOT NULL,
    rationale TEXT
);
CREATE TABLE IF NOT EXISTS dispute (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id INTEGER NOT NULL REFERENCES finding(id),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    visit_id INTEGER,
    finding_id INTEGER,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

_NOTE_RE = re.compile(r"^N-(\d+)\.\d+$")
_PHOTO_RE = re.compile(r"^P-(\d+)$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


def _loads(value: str | None) -> Any:
    return None if value is None else json.loads(value)


class Store:
    def __init__(self, db_path: str | Path):
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # ---- low-level helpers ----------------------------------------------

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    # ---- location -------------------------------------------------------

    def create_location(self, name: str, address: str | None = None, brand: str | None = None,
                        standards_version: str | None = None, google_place_id: str | None = None) -> int:
        cur = self._exec(
            "INSERT INTO location (name, address, google_place_id, brand, standards_version) VALUES (?,?,?,?,?)",
            (name, address, google_place_id, brand, standards_version),
        )
        return cur.lastrowid

    def get_location(self, location_id: int) -> dict | None:
        row = self._one("SELECT * FROM location WHERE id = ?", (location_id,))
        return dict(row) if row else None

    def list_locations(self) -> list[dict]:
        return [dict(r) for r in self._all("SELECT * FROM location ORDER BY id")]

    def set_place_id(self, location_id: int, place_id: str) -> None:
        self._exec("UPDATE location SET google_place_id = ? WHERE id = ?", (place_id, location_id))

    # ---- visit ----------------------------------------------------------

    def create_visit(self, location_id: int, consultant_name: str, visit_date: date,
                     standards_version: str | None) -> int:
        cur = self._exec(
            "INSERT INTO visit (location_id, consultant_name, visit_date, started_at, status, standards_version)"
            " VALUES (?,?,?,?,'in_progress',?)",
            (location_id, consultant_name, visit_date.isoformat(), _now(), standards_version),
        )
        return cur.lastrowid

    def get_visit(self, visit_id: int) -> dict | None:
        row = self._one("SELECT * FROM visit WHERE id = ?", (visit_id,))
        if row is None:
            return None
        d = dict(row)
        d["visit_date"] = date.fromisoformat(d["visit_date"])
        d["prompt_versions"] = _loads(d["prompt_versions"])
        d["model_ids"] = _loads(d["model_ids"])
        return d

    def recover_interrupted(self) -> list[int]:
        """Visits left in `assessing` by a restart mid-assessment go back to `in_progress` so they can be ended again."""
        ids = [r["id"] for r in self._all("SELECT id FROM visit WHERE status = 'assessing'")]
        for vid in ids:
            self.set_visit_status(vid, "in_progress")
            self.log_event(vid, "assessment_interrupted", {"note": "server restarted during assessment; end the visit again"})
        return ids

    def set_visit_status(self, visit_id: int, status: str) -> None:
        if status not in VISIT_STATUSES:
            raise InvalidTransition(f"unknown status {status!r}")
        with self._lock:
            row = self._conn.execute("SELECT status FROM visit WHERE id = ?", (visit_id,)).fetchone()
            if row is None:
                raise KeyError(f"visit {visit_id} not found")
            current = row["status"]
            if status not in ALLOWED_TRANSITIONS[current]:
                raise InvalidTransition(f"{current} -> {status} not allowed")
            ended = _now() if current == "in_progress" and status == "assessing" else None
            self._conn.execute(
                "UPDATE visit SET status = ?, ended_at = COALESCE(?, ended_at) WHERE id = ?",
                (status, ended, visit_id),
            )
            self._conn.commit()

    # ---- evidence -------------------------------------------------------

    def add_evidence(self, visit_id: int, unit: EvidenceUnit) -> None:
        self._exec(
            "INSERT INTO evidence_unit (id, visit_id, type, text, zone, hedge_flags, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (unit.id, visit_id, unit.type, unit.text, unit.zone, json.dumps(unit.hedges), _now()),
        )

    def put_evidence(self, visit_id: int, unit: EvidenceUnit) -> None:
        """Insert, or replace the text of an existing unit with the same id (checklist answers can change)."""
        if self.get_evidence(visit_id, unit.id) is None:
            self.add_evidence(visit_id, unit)
        else:
            self._exec("UPDATE evidence_unit SET text = ?, hedge_flags = ? WHERE visit_id = ? AND id = ?",
                       (unit.text, json.dumps(unit.hedges), visit_id, unit.id))

    @staticmethod
    def _unit(row: sqlite3.Row) -> EvidenceUnit:
        return EvidenceUnit(id=row["id"], type=row["type"], text=row["text"], zone=row["zone"],
                            hedges=json.loads(row["hedge_flags"]))

    def list_evidence(self, visit_id: int) -> list[EvidenceUnit]:
        rows = self._all("SELECT * FROM evidence_unit WHERE visit_id = ? ORDER BY seq", (visit_id,))
        return [self._unit(r) for r in rows]

    def get_evidence(self, visit_id: int, evidence_id: str) -> EvidenceUnit | None:
        row = self._one("SELECT * FROM evidence_unit WHERE visit_id = ? AND id = ?", (visit_id, evidence_id))
        return self._unit(row) if row else None

    def _next_number(self, visit_id: int, pattern: re.Pattern) -> int:
        rows = self._all("SELECT id FROM evidence_unit WHERE visit_id = ?", (visit_id,))
        nums = [int(m.group(1)) for r in rows if (m := pattern.match(r["id"]))]
        return max(nums, default=0) + 1

    def next_note_number(self, visit_id: int) -> int:
        return self._next_number(visit_id, _NOTE_RE)

    def next_photo_number(self, visit_id: int) -> int:
        return self._next_number(visit_id, _PHOTO_RE)

    # ---- checklist ------------------------------------------------------

    def set_checklist(self, visit_id: int, standard_id: str, answer: str) -> None:
        if answer not in ("Y", "N", "NA"):
            raise ValueError(f"invalid checklist answer {answer!r}")
        self._exec(
            "INSERT INTO checklist_answer (visit_id, standard_id, answer) VALUES (?,?,?)"
            " ON CONFLICT (visit_id, standard_id) DO UPDATE SET answer = excluded.answer",
            (visit_id, standard_id, answer),
        )

    def list_checklist(self, visit_id: int) -> dict[str, str]:
        rows = self._all("SELECT standard_id, answer FROM checklist_answer WHERE visit_id = ? ORDER BY standard_id",
                         (visit_id,))
        return {r["standard_id"]: r["answer"] for r in rows}

    # ---- probes ---------------------------------------------------------

    def add_probe(self, visit_id: int, candidate: ProbeCandidate) -> int:
        cur = self._exec(
            "INSERT INTO probe (visit_id, evidence_unit_id, standard_id, question, options, decision_impact)"
            " VALUES (?,?,?,?,?,?)",
            (visit_id, candidate.evidence_id, candidate.standard_id, candidate.question,
             json.dumps([o.model_dump() for o in candidate.options]), candidate.why),
        )
        return cur.lastrowid

    def answer_probe(self, probe_id: int, answer: str | None) -> None:
        status = "skipped" if answer is None else "answered"
        self._exec("UPDATE probe SET answer = ?, status = ?, answered_at = ? WHERE id = ?",
                   (answer, status, _now(), probe_id))

    def open_probe_count(self, visit_id: int) -> int:
        return self._one("SELECT COUNT(*) AS n FROM probe WHERE visit_id = ? AND status = 'open'",
                         (visit_id,))["n"]

    def probe_count(self, visit_id: int) -> int:
        return self._one("SELECT COUNT(*) AS n FROM probe WHERE visit_id = ?", (visit_id,))["n"]

    def list_probes(self, visit_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM probe WHERE visit_id = ? ORDER BY id", (visit_id,))
        return [
            {"id": r["id"], "n": n, "visit_id": r["visit_id"], "evidence_id": r["evidence_unit_id"],
             "standard_id": r["standard_id"], "question": r["question"], "options": json.loads(r["options"]),
             "why": r["decision_impact"], "answer": r["answer"], "status": r["status"]}
            for n, r in enumerate(rows, start=1)
        ]

    def get_probe(self, probe_id: int) -> dict | None:
        row = self._one("SELECT visit_id FROM probe WHERE id = ?", (probe_id,))
        if row is None:
            return None
        return next(p for p in self.list_probes(row["visit_id"]) if p["id"] == probe_id)

    # ---- findings -------------------------------------------------------

    @staticmethod
    def _finding(r: sqlite3.Row) -> dict:
        return {
            "id": r["id"], "visit_id": r["visit_id"], "status": r["status"], "standard_id": r["standard_id"],
            "severity_proposed": r["severity_proposed"], "severity_final": r["severity_final"],
            "evidence": json.loads(r["evidence"]), "reasoning": r["ai_reasoning"],
            "verify_on_site": bool(r["verify_on_site"]), "consultant_decision": r["consultant_decision"],
            "decision_reason": r["decision_reason"], "decision_bulk": bool(r["decision_bulk"]),
            "deadline": _loads(r["deadline"]), "action_text": _loads(r["action_text"]),
        }

    def replace_draft_findings(self, visit_id: int, findings: list[dict]) -> list[int]:
        ids: list[int] = []
        with self._lock:
            try:
                self._conn.execute("DELETE FROM finding WHERE visit_id = ?", (visit_id,))
                for f in findings:
                    cur = self._conn.execute(
                        "INSERT INTO finding (visit_id, status, standard_id, severity_proposed, evidence,"
                        " ai_reasoning, verify_on_site) VALUES (?,?,?,?,?,?,?)",
                        (visit_id, f["status"], f.get("standard_id"), f.get("severity"),
                         json.dumps(f.get("evidence", [])), f.get("reasoning"),
                         int(bool(f.get("verify_on_site", False)))),
                    )
                    ids.append(cur.lastrowid)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return ids

    def list_findings(self, visit_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM finding WHERE visit_id = ? ORDER BY id", (visit_id,))
        return [self._finding(r) for r in rows]

    def get_finding(self, finding_id: int) -> dict | None:
        row = self._one("SELECT * FROM finding WHERE id = ?", (finding_id,))
        return self._finding(row) if row else None

    def decide_finding(self, finding_id: int, decision: str, severity_final: str | None,
                       reason: str | None, bulk: bool = False) -> None:
        self._exec(
            "UPDATE finding SET consultant_decision = ?, severity_final = ?, decision_reason = ?,"
            " decision_bulk = ? WHERE id = ?",
            (decision, severity_final, reason, int(bulk), finding_id),
        )

    def set_finding_plan(self, finding_id: int, deadline: dict | None, action_text: dict | None) -> None:
        self._exec("UPDATE finding SET deadline = ?, action_text = ? WHERE id = ?",
                   (_dumps(deadline), _dumps(action_text), finding_id))

    # ---- reviews --------------------------------------------------------

    def save_review_snapshot(self, visit_id: int, snapshot: dict) -> None:
        self._exec(
            "INSERT INTO review_snapshot (visit_id, snapshot, saved_at) VALUES (?,?,?)"
            " ON CONFLICT (visit_id) DO UPDATE SET snapshot = excluded.snapshot, saved_at = excluded.saved_at",
            (visit_id, json.dumps(snapshot, default=str), _now()),
        )

    def get_review_snapshot(self, visit_id: int) -> dict | None:
        row = self._one("SELECT snapshot FROM review_snapshot WHERE visit_id = ?", (visit_id,))
        return json.loads(row["snapshot"]) if row else None

    def save_themes(self, visit_id: int, themes: list[dict]) -> None:
        with self._lock:
            try:
                self._conn.execute("DELETE FROM review_theme WHERE visit_id = ?", (visit_id,))
                for t in themes:
                    review_ids = list(t.get("review_ids", []))
                    self._conn.execute(
                        "INSERT INTO review_theme (visit_id, theme, review_ids, mention_count, category)"
                        " VALUES (?,?,?,?,?)",
                        (visit_id, t["theme"], json.dumps(review_ids),
                         t.get("mention_count", len(set(review_ids))), t.get("category")),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def list_themes(self, visit_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM review_theme WHERE visit_id = ? ORDER BY id", (visit_id,))
        return [{"id": r["id"], "visit_id": r["visit_id"], "theme": r["theme"],
                 "review_ids": json.loads(r["review_ids"]), "mention_count": r["mention_count"],
                 "category": r["category"]} for r in rows]

    def save_links(self, visit_id: int, links: list[dict]) -> None:
        with self._lock:
            try:
                self._conn.execute("DELETE FROM link WHERE visit_id = ?", (visit_id,))
                for lk in links:
                    self._conn.execute(
                        "INSERT INTO link (visit_id, theme_index, finding_id, category, link_type, rationale)"
                        " VALUES (?,?,?,?,?,?)",
                        (visit_id, lk.get("theme_index"), lk.get("finding_id"), lk.get("category"),
                         lk["link_type"], lk.get("rationale")),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def list_links(self, visit_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM link WHERE visit_id = ? ORDER BY id", (visit_id,))
        return [dict(r) for r in rows]

    # ---- disputes -------------------------------------------------------

    def add_dispute(self, finding_id: int, text: str) -> int:
        cur = self._exec("INSERT INTO dispute (finding_id, text, created_at) VALUES (?,?,?)",
                         (finding_id, text, _now()))
        return cur.lastrowid

    def list_disputes(self, visit_id: int) -> list[dict]:
        rows = self._all(
            "SELECT d.* FROM dispute d JOIN finding f ON f.id = d.finding_id WHERE f.visit_id = ? ORDER BY d.id",
            (visit_id,),
        )
        return [dict(r) for r in rows]

    # ---- event log (append-only: no update or delete methods) -----------

    def log_event(self, visit_id: int | None, kind: str, payload: dict, finding_id: int | None = None) -> int:
        cur = self._exec(
            "INSERT INTO event_log (visit_id, finding_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
            (visit_id, finding_id, kind, json.dumps(payload, default=str), _now()),
        )
        return cur.lastrowid

    def list_events(self, visit_id: int, finding_id: int | None = None) -> list[dict]:
        if finding_id is None:
            rows = self._all("SELECT * FROM event_log WHERE visit_id = ? ORDER BY id", (visit_id,))
        else:
            rows = self._all(
                "SELECT * FROM event_log WHERE visit_id = ? AND (finding_id = ? OR finding_id IS NULL) ORDER BY id",
                (visit_id, finding_id),
            )
        return [{"id": r["id"], "visit_id": r["visit_id"], "finding_id": r["finding_id"], "kind": r["kind"],
                 "payload": json.loads(r["payload"]), "created_at": r["created_at"]} for r in rows]
