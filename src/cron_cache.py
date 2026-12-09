"""Persistent SQLite cache for tracking new, updated, and cancelled ZVG auctions across cron runs."""

import os
import sqlite3
import time
from typing import Any, Optional

from .models import ZvgSummary

DEFAULT_CACHE_DIR = os.environ.get("ZVG_CACHE_DIR", os.path.expanduser("~/.cache/zvg-mcp"))
DEFAULT_DB_PATH = os.path.join(DEFAULT_CACHE_DIR, "cron_cache.db")


def _item_key(item: ZvgSummary) -> str:
    """Stable unique identifier per auction even when zvg_id is missing (cancelled rows)."""
    if item.zvg_id:
        return f"{item.land_abk}:{item.zvg_id}"
    return f"{item.land_abk}:az:{item.aktenzeichen}"


class ZvgCronCache:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10.0)

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_auctions (
                    job_id TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    zvg_id TEXT,
                    land_abk TEXT NOT NULL,
                    aktenzeichen TEXT NOT NULL,
                    letzte_aktualisierung TEXT,
                    termin_iso TEXT,
                    verkehrswert_eur REAL,
                    aufgehoben INTEGER NOT NULL DEFAULT 0,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    PRIMARY KEY (job_id, item_key)
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_zvg_seen_job ON seen_auctions (job_id)")
            conn.commit()

    def diff_and_update(
        self,
        job_id: str,
        items: list[ZvgSummary],
        auto_mark: bool = True,
    ) -> dict[str, list[dict[str, Any]]]:
        """
        Compare current search results against stored state for job_id.
        Returns dict with keys: 'new', 'updated', 'newly_cancelled'.
        """
        if not items:
            return {"new": [], "updated": [], "newly_cancelled": []}

        with self._get_conn() as conn:
            cur = conn.execute(
                """
                SELECT item_key, land_abk, aktenzeichen, letzte_aktualisierung, termin_iso, verkehrswert_eur, aufgehoben
                FROM seen_auctions
                WHERE job_id = ?
                """,
                (job_id,),
            )
            existing = {}
            existing_by_az = {}
            for row in cur.fetchall():
                rec = {
                    "item_key": row[0],
                    "letzte_aktualisierung": row[3],
                    "termin_iso": row[4],
                    "verkehrswert_eur": row[5],
                    "aufgehoben": bool(row[6]),
                }
                existing[row[0]] = rec
                if row[2]:
                    existing_by_az[(row[1], row[2])] = rec

        new_items: list[dict[str, Any]] = []
        updated_items: list[dict[str, Any]] = []
        cancelled_items: list[dict[str, Any]] = []

        for item in items:
            key = _item_key(item)
            prev = existing.get(key)
            if prev is None and item.aufgehoben and item.aktenzeichen:
                prev = existing_by_az.get((item.land_abk, item.aktenzeichen))

            if prev is None:
                if item.aufgehoben:
                    cancelled_items.append({"status": "cancelled", "item": item.model_dump()})
                else:
                    new_items.append({"status": "new", "item": item.model_dump()})
                continue

            if item.aufgehoben and not prev["aufgehoben"]:
                cancelled_items.append(
                    {"status": "newly_cancelled", "previous": prev, "item": item.model_dump()}
                )
            elif (
                (item.letzte_aktualisierung and item.letzte_aktualisierung != prev["letzte_aktualisierung"])
                or (item.termin_iso and item.termin_iso != prev["termin_iso"])
                or (item.verkehrswert_eur is not None and item.verkehrswert_eur != prev["verkehrswert_eur"])
            ):
                updated_items.append(
                    {"status": "updated", "previous": prev, "item": item.model_dump()}
                )

        if auto_mark:
            self.upsert_items(job_id, items)

        return {
            "new": new_items,
            "updated": updated_items,
            "newly_cancelled": cancelled_items,
        }

    def upsert_items(self, job_id: str, items: list[ZvgSummary]) -> None:
        if not items:
            return
        now = time.time()
        rows = [
            (
                job_id,
                _item_key(item),
                item.zvg_id,
                item.land_abk,
                item.aktenzeichen,
                item.letzte_aktualisierung,
                item.termin_iso,
                item.verkehrswert_eur,
                1 if item.aufgehoben else 0,
                now,
                now,
            )
            for item in items
        ]
        with self._get_conn() as conn:
            conn.executemany(
                """
                INSERT INTO seen_auctions (
                    job_id, item_key, zvg_id, land_abk, aktenzeichen,
                    letzte_aktualisierung, termin_iso, verkehrswert_eur,
                    aufgehoben, first_seen_at, last_seen_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, item_key) DO UPDATE SET
                    zvg_id = COALESCE(excluded.zvg_id, seen_auctions.zvg_id),
                    letzte_aktualisierung = excluded.letzte_aktualisierung,
                    termin_iso = excluded.termin_iso,
                    verkehrswert_eur = excluded.verkehrswert_eur,
                    aufgehoben = excluded.aufgehoben,
                    last_seen_at = excluded.last_seen_at
                """,
                rows,
            )
            conn.commit()

    def reset_job(self, job_id: str) -> int:
        with self._get_conn() as conn:
            cur = conn.execute("DELETE FROM seen_auctions WHERE job_id = ?", (job_id,))
            conn.commit()
            return cur.rowcount

    def get_job_stats(self, job_id: str) -> dict[str, Any]:
        with self._get_conn() as conn:
            cur = conn.execute(
                "SELECT COUNT(*), MIN(first_seen_at), MAX(last_seen_at) FROM seen_auctions WHERE job_id = ?",
                (job_id,),
            )
            count, first_seen, last_seen = cur.fetchone()
            return {
                "job_id": job_id,
                "tracked_auctions": count or 0,
                "first_seen_timestamp": first_seen,
                "last_seen_timestamp": last_seen,
            }
