from __future__ import annotations

import json
import logging
import sqlite3
import threading
from array import array
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

log = logging.getLogger(__name__)

TERMINAL_STATUSES = {"published", "skipped_ad", "skipped_dup", "skipped_filter", "failed"}
ACTIVE_STATUSES = {"ready", "published"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    source_id   INTEGER PRIMARY KEY,
    username    TEXT,
    title       TEXT,
    last_msg_id INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id         INTEGER NOT NULL,
    source_username   TEXT,
    first_msg_id      INTEGER NOT NULL,
    msg_ids           TEXT NOT NULL,
    grouped_id        INTEGER,
    original_text     TEXT NOT NULL DEFAULT '',
    norm_text         TEXT NOT NULL DEFAULT '',
    norm_hash         TEXT,
    embedding         BLOB,
    media_hash        TEXT,
    media_phash       TEXT,
    rewritten_text    TEXT,
    status            TEXT NOT NULL,
    reason            TEXT,
    attempts          INTEGER NOT NULL DEFAULT 0,
    next_retry_at     TEXT,
    published_msg_id  INTEGER,
    published_at      TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    UNIQUE(source_id, first_msg_id)
);

CREATE INDEX IF NOT EXISTS idx_posts_status    ON posts(status);
CREATE INDEX IF NOT EXISTS idx_posts_published ON posts(published_at);
CREATE INDEX IF NOT EXISTS idx_posts_hash      ON posts(norm_hash);
CREATE INDEX IF NOT EXISTS idx_posts_media     ON posts(media_hash);
CREATE INDEX IF NOT EXISTS idx_posts_retry     ON posts(status, next_retry_at);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def encode_embedding(values: Sequence[float] | None) -> bytes | None:
    if not values:
        return None
    return array("f", values).tobytes()


def decode_embedding(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    values = array("f")
    values.frombytes(blob)
    return list(values)


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Добавляет новые колонки в уже существующую базу без потери данных."""
        columns = {
            str(row["name"])
            for row in self._conn.execute("PRAGMA table_info(posts)").fetchall()
        }
        if "media_phash" not in columns:
            self._conn.execute("ALTER TABLE posts ADD COLUMN media_phash TEXT")
            log.info("База обновлена: добавлено поле media_phash")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_phash ON posts(media_phash)"
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- sources ----------

    def upsert_source(self, source_id: int, username: str | None, title: str | None) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sources (source_id, username, title, last_msg_id, updated_at)
                VALUES (?, ?, ?, 0, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    username = excluded.username,
                    title = excluded.title,
                    updated_at = excluded.updated_at
                """,
                (source_id, username, title, iso(utcnow())),
            )
            self._conn.commit()

    def get_last_msg_id(self, source_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_msg_id FROM sources WHERE source_id = ?", (source_id,)
            ).fetchone()
        return int(row["last_msg_id"]) if row else 0

    def bump_last_msg_id(self, source_id: int, msg_id: int) -> None:
        if msg_id <= 0:
            return
        with self._lock:
            self._conn.execute(
                """
                UPDATE sources
                SET last_msg_id = MAX(last_msg_id, ?), updated_at = ?
                WHERE source_id = ?
                """,
                (msg_id, iso(utcnow()), source_id),
            )
            self._conn.commit()

    def list_sources(self) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute("SELECT * FROM sources ORDER BY source_id"))

    # ---------- posts ----------

    def claim_post(
        self,
        *,
        source_id: int,
        source_username: str | None,
        first_msg_id: int,
        msg_ids: Sequence[int],
        grouped_id: int | None,
        original_text: str,
        norm_text: str,
        norm_hash: str | None,
        media_hash: str | None,
        media_phash: str | None = None,
    ) -> sqlite3.Row:
        now = iso(utcnow())
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM posts WHERE source_id = ? AND first_msg_id = ?",
                (source_id, first_msg_id),
            ).fetchone()
            if row is not None:
                return row
            self._conn.execute(
                """
                INSERT INTO posts (
                    source_id, source_username, first_msg_id, msg_ids, grouped_id,
                    original_text, norm_text, norm_hash, media_hash, media_phash,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                """,
                (
                    source_id,
                    source_username,
                    first_msg_id,
                    json.dumps(list(msg_ids)),
                    grouped_id,
                    original_text,
                    norm_text,
                    norm_hash,
                    media_hash,
                    media_phash,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM posts WHERE source_id = ? AND first_msg_id = ?",
                (source_id, first_msg_id),
            ).fetchone()
        if row is None:  # pragma: no cover - защита от неверной логики
            raise RuntimeError("Не удалось создать запись поста")
        return row

    def update_post(self, post_id: int, **fields: Any) -> None:
        allowed = {
            "status",
            "reason",
            "rewritten_text",
            "norm_hash",
            "norm_text",
            "embedding",
            "media_hash",
            "media_phash",
            "attempts",
            "next_retry_at",
            "published_msg_id",
            "published_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Нельзя обновлять поля: {sorted(unknown)}")
        if not fields:
            return
        fields["updated_at"] = iso(utcnow())
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = list(fields.values()) + [post_id]
        with self._lock:
            self._conn.execute(f"UPDATE posts SET {assignments} WHERE id = ?", values)
            self._conn.commit()

    def mark_published(self, post_id: int, published_msg_id: int | None) -> None:
        now = iso(utcnow())
        with self._lock:
            self._conn.execute(
                """
                UPDATE posts
                SET status = 'published', published_msg_id = ?, published_at = ?,
                    next_retry_at = NULL, reason = NULL, updated_at = ?
                WHERE id = ?
                """,
                (published_msg_id, now, now, post_id),
            )
            self._conn.commit()

    def mark_retry(self, post_id: int, error: str, max_attempts: int) -> str:
        now = utcnow()
        with self._lock:
            row = self._conn.execute(
                "SELECT attempts FROM posts WHERE id = ?", (post_id,)
            ).fetchone()
            attempts = int(row["attempts"]) + 1 if row else 1
            if attempts >= max_attempts:
                status = "failed"
                next_retry = None
            else:
                status = "retry"
                delay = min(6 * 3600, 60 * (2 ** (attempts - 1)))
                next_retry = iso(now + timedelta(seconds=delay))
            self._conn.execute(
                """
                UPDATE posts
                SET status = ?, reason = ?, attempts = ?, next_retry_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, error[:1000], attempts, next_retry, iso(now), post_id),
            )
            self._conn.commit()
        return status

    def postpone(self, post_id: int, seconds: int = 600) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE posts SET next_retry_at = ?, updated_at = ? WHERE id = ?",
                (iso(utcnow() + timedelta(seconds=seconds)), iso(utcnow()), post_id),
            )
            self._conn.commit()

    def reset_processing(self) -> int:
        with self._lock:
            cursor = self._conn.execute(
                """
                UPDATE posts
                SET status = 'retry', next_retry_at = ?, updated_at = ?
                WHERE status = 'processing'
                """,
                (iso(utcnow()), iso(utcnow())),
            )
            self._conn.commit()
        return cursor.rowcount

    def due_retries(self, limit: int = 20) -> list[sqlite3.Row]:
        now = iso(utcnow())
        with self._lock:
            return list(
                self._conn.execute(
                    """
                    SELECT * FROM posts
                    WHERE status = 'retry'
                      AND (next_retry_at IS NULL OR next_retry_at <= ?)
                    ORDER BY next_retry_at
                    LIMIT ?
                    """,
                    (now, limit),
                )
            )

    def recent_for_dedupe(self, window_days: int) -> list[sqlite3.Row]:
        cutoff = iso(utcnow() - timedelta(days=window_days))
        with self._lock:
            return list(
                self._conn.execute(
                    """
                    SELECT id, norm_text, norm_hash, embedding, media_hash, media_phash,
                           status, published_at, created_at
                    FROM posts
                    WHERE status IN ('ready', 'published', 'retry')
                      AND COALESCE(published_at, created_at) >= ?
                    """,
                    (cutoff,),
                )
            )

    def find_by_hash(self, norm_hash: str, window_days: int, exclude_id: int) -> sqlite3.Row | None:
        cutoff = iso(utcnow() - timedelta(days=window_days))
        with self._lock:
            return self._conn.execute(
                """
                SELECT id, norm_hash, published_at, created_at
                FROM posts
                WHERE norm_hash = ? AND id <> ?
                  AND status IN ('ready', 'published', 'retry')
                  AND COALESCE(published_at, created_at) >= ?
                LIMIT 1
                """,
                (norm_hash, exclude_id, cutoff),
            ).fetchone()

    def find_by_media(self, media_hash: str, window_days: int, exclude_id: int) -> sqlite3.Row | None:
        cutoff = iso(utcnow() - timedelta(days=window_days))
        with self._lock:
            return self._conn.execute(
                """
                SELECT id, media_hash, published_at, created_at
                FROM posts
                WHERE media_hash = ? AND id <> ?
                  AND status IN ('ready', 'published', 'retry')
                  AND COALESCE(published_at, created_at) >= ?
                LIMIT 1
                """,
                (media_hash, exclude_id, cutoff),
            ).fetchone()

    def recent_media_phashes(
        self, window_days: int, exclude_id: int = 0
    ) -> list[sqlite3.Row]:
        """Недавние перцептивные хеши медиа для сравнения по расстоянию Хэмминга."""
        cutoff = iso(utcnow() - timedelta(days=window_days))
        with self._lock:
            return list(
                self._conn.execute(
                    """
                    SELECT id, media_phash, published_at, created_at
                    FROM posts
                    WHERE media_phash IS NOT NULL
                      AND id <> ?
                      AND status IN ('ready', 'published', 'retry')
                      AND COALESCE(published_at, created_at) >= ?
                    """,
                    (exclude_id, cutoff),
                )
            )

    def count_published_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM posts WHERE status = 'published' AND published_at >= ?",
                (iso(start),),
            ).fetchone()
        return int(row["c"]) if row else 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS c FROM posts GROUP BY status"
            ).fetchall()
        result = {str(row["status"]): int(row["c"]) for row in rows}
        result["_published_today"] = self.count_published_today()
        return result
