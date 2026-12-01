"""What znote remembers between runs: one SQLite file in the state folder.

Two tables matter:
  occurrence  one row per followed meeting occurrence (when it is, what state it is in, which
              note belongs to it).
  material    one row per recording, transcript or summary that was matched to an occurrence.

Everything is keyed by the occurrence key from the calendar, never by title or Zoom link, so
two meetings with the same name or the same link cannot be mixed up. Because the state is on
disk, a restart or an interrupted run continues where it stopped.
"""

from __future__ import annotations

import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .locks import lock as lock_file
from typing import IO, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS occurrence (
    key TEXT PRIMARY KEY,
    short TEXT NOT NULL UNIQUE,
    series TEXT NOT NULL,
    subject TEXT NOT NULL,
    organizer TEXT NOT NULL DEFAULT '',
    organizer_name TEXT NOT NULL DEFAULT '',
    start_utc TEXT NOT NULL,
    end_utc TEXT NOT NULL,
    moved_from_utc TEXT,
    cal_status TEXT NOT NULL,
    link_field TEXT,
    state TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    used_set TEXT NOT NULL DEFAULT '',
    note_path TEXT,
    note_stale INTEGER NOT NULL DEFAULT 0,
    retry_after_utc TEXT,
    clear_note INTEGER NOT NULL DEFAULT 0,
    updated_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS material (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL,
    kind TEXT NOT NULL,
    origin TEXT NOT NULL,
    files TEXT NOT NULL DEFAULT '[]',
    summaries TEXT NOT NULL DEFAULT '[]',
    unused TEXT NOT NULL DEFAULT '',
    occurrence_key TEXT,
    status TEXT NOT NULL,
    candidates TEXT NOT NULL DEFAULT '',
    started_utc TEXT,
    first_seen_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS offered (
    occurrence_key TEXT NOT NULL,
    block TEXT NOT NULL,
    hash TEXT NOT NULL,
    PRIMARY KEY (occurrence_key, block, hash)
);
"""


class Busy(Exception):
    """Another znote run holds the lock."""


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


class State:
    """Open the state folder. Use as `with State(folder) as state:` so the lock is released."""

    def __init__(self, folder: Path, *, lock: bool = True) -> None:
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
        self._lock: IO[str] | None = None
        if lock:
            self._lock = open(folder / "lock", "w")
            try:
                lock_file(self._lock, wait=False)
            except OSError as err:
                self._lock.close()
                raise Busy("Another znote run is in progress. Try again in a minute.") from err
        self.db = sqlite3.connect(folder / "znote.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def __enter__(self) -> "State":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.db.commit()
        self.db.close()
        if self._lock:
            self._lock.close()
            self._lock = None

    # ---- meta ----

    def get(self, key: str, default: str = "") -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def put(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?", (key, value, value))
        self.db.commit()

    def problems(self) -> dict[str, str]:
        """Problems that are still open, by key (see pipeline.problem)."""
        rows = self.db.execute("SELECT key, value FROM meta WHERE key LIKE 'problem:%' AND value != ''").fetchall()
        return {row["key"][len("problem:") :]: row["value"] for row in rows}

    def salt(self) -> str:
        """Random value mixed into meeting ID hashes, made once per installation."""
        value = self.get("salt")
        if not value:
            value = secrets.token_hex(16)
            self.put("salt", value)
        return value

    # ---- occurrences ----

    def occurrence(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM occurrence WHERE key = ?", (key,)).fetchone()

    def by_short(self, short: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM occurrence WHERE short = ?", (short.strip().lower(),)).fetchone()

    def occurrences(self, where: str = "1", args: Iterable[object] = ()) -> list[sqlite3.Row]:
        return self.db.execute(f"SELECT * FROM occurrence WHERE {where} ORDER BY start_utc, key", tuple(args)).fetchall()

    def insert_occurrence(self, **fields: object) -> None:
        columns = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        self.db.execute(f"INSERT INTO occurrence ({columns}) VALUES ({marks})", tuple(fields.values()))
        self.db.commit()

    def update_occurrence(self, key: str, now: datetime, **fields: object) -> None:
        fields["updated_utc"] = iso(now)
        assignments = ", ".join(f"{column} = ?" for column in fields)
        self.db.execute(f"UPDATE occurrence SET {assignments} WHERE key = ?", (*fields.values(), key))
        self.db.commit()

    # ---- materials ----

    def material_at(self, path: Path) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM material WHERE path = ?", (str(path),)).fetchone()

    def material(self, material_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM material WHERE id = ?", (material_id,)).fetchone()

    def materials_for(self, key: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM material WHERE occurrence_key = ? AND status IN ('matched', 'assigned') ORDER BY id", (key,)).fetchall()

    def materials(self, status: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM material WHERE status = ? ORDER BY id", (status,)).fetchall()

    def save_material(self, path: Path, now: datetime, **fields: object) -> int:
        """Insert or update the row for this path. Returns its id."""
        row = self.material_at(path)
        if row is None:
            fields = {"path": str(path), "first_seen_utc": iso(now), **fields}
            columns, marks = ", ".join(fields), ", ".join("?" for _ in fields)
            cursor = self.db.execute(f"INSERT INTO material ({columns}) VALUES ({marks})", tuple(fields.values()))
            self.db.commit()
            return int(cursor.lastrowid)
        assignments = ", ".join(f"{column} = ?" for column in fields)
        self.db.execute(f"UPDATE material SET {assignments} WHERE id = ?", (*fields.values(), row["id"]))
        self.db.commit()
        return int(row["id"])

    def all_materials(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM material ORDER BY id").fetchall()

    # ---- generated versions already offered next to an edited block ----

    def offered(self, key: str, block: str) -> set[str]:
        """Fingerprints of every version of this block that was offered before."""
        rows = self.db.execute("SELECT hash FROM offered WHERE occurrence_key = ? AND block = ?", (key, block)).fetchall()
        return {row["hash"] for row in rows}

    def add_offered(self, key: str, block: str, digest: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO offered (occurrence_key, block, hash) VALUES (?, ?, ?)", (key, block, digest))
        self.db.commit()
