"""Numbered, opt-in SQLite migration framework.

This module only registers/runs migrations when explicitly invoked.  It does not
run during application import or start-up.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up: Callable[[sqlite3.Connection], None]


class MigrationRunner:
    def __init__(self, database: str | Path, migrations: Iterable[Migration]):
        self.database = Path(database)
        self.migrations = tuple(sorted(migrations, key=lambda item: item.version))

    def _ensure_history(self, connection: sqlite3.Connection) -> None:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )

    def applied_versions(self) -> set[int]:
        if not self.database.exists():
            return set()
        uri = self.database.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=30)
        try:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            if table is None:
                return set()
            return {int(row[0]) for row in connection.execute("SELECT version FROM schema_migrations")}
        finally:
            connection.close()

    def migrate(self) -> list[int]:
        """Apply pending numbered migrations explicitly. Production use is opt-in."""
        self.database.parent.mkdir(parents=True, exist_ok=True)
        applied_now: list[int] = []
        connection = sqlite3.connect(str(self.database), timeout=30)
        try:
            connection.execute("PRAGMA busy_timeout=30000")
            self._ensure_history(connection)
            already = {int(row[0]) for row in connection.execute("SELECT version FROM schema_migrations")}
            for migration in self.migrations:
                if migration.version in already:
                    continue
                with connection:
                    migration.up(connection)
                    connection.execute(
                        "INSERT INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
                        (migration.version, migration.name, datetime.now(timezone.utc).isoformat(timespec="seconds")),
                    )
                applied_now.append(migration.version)
        finally:
            connection.close()
        return applied_now
