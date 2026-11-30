"""Instance-local, cross-process sliding windows; never store chat or raw identity."""

import math
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from typing import Callable


LOCK_TIMEOUT_SECONDS = 0.25


def rate_limit_path(configured: str = "") -> Path:
    path = Path(configured) if configured else (
        Path(tempfile.gettempdir()) / "fabric-demo-gallery" / "fabby-limits.sqlite3"
    )
    normalized = str(path).replace("\\", "/").lower()
    if not path.is_absolute() or normalized.startswith(("//", "/home/")) or normalized == "/home":
        raise ValueError("Rate limits require an absolute local ephemeral path")
    path = path.resolve()
    normalized = str(path).replace("\\", "/").lower()
    if normalized.startswith(("//", "/home/")) or normalized == "/home":
        raise ValueError("Rate limits cannot use a shared home or network path")
    return path


class SlidingWindowLimiter:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self.clock = clock

    def consume(self, user_hash: str) -> int:
        """Return retry seconds, or atomically reserve an attempt and return zero."""
        if not re.fullmatch(r"[0-9a-f]{64}", user_hash):
            raise ValueError("A hashed identity is required")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            self.path, timeout=LOCK_TIMEOUT_SECONDS, isolation_level=None,
        )
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS attempts "
                "(user_hash TEXT NOT NULL, attempted_at REAL NOT NULL)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS attempts_user_time ON attempts(user_hash, attempted_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS attempts_time ON attempts(attempted_at)"
            )
            now = self.clock()
            connection.execute("DELETE FROM attempts WHERE attempted_at <= ?", (now - 3600,))
            times = [
                row[0] for row in connection.execute(
                    "SELECT attempted_at FROM attempts WHERE user_hash = ? ORDER BY attempted_at",
                    (user_hash,),
                )
            ]
            minute = [timestamp for timestamp in times if timestamp > now - 60]
            delays = []
            if len(minute) >= 10:
                delays.append(minute[-10] + 60 - now)
            if len(times) >= 60:
                delays.append(times[-60] + 3600 - now)
            retry_after = max(1, math.ceil(max(delays))) if delays else 0
            if not retry_after:
                connection.execute(
                    "INSERT INTO attempts(user_hash, attempted_at) VALUES (?, ?)", (user_hash, now),
                )
            connection.commit()
            return retry_after
        finally:
            connection.close()
