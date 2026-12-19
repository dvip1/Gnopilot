"""Local chat metadata. Never cache messages, drafts or credentials."""
import datetime as dt
from pathlib import Path
import sqlite3
from contextlib import closing


def local_time(stamp):
    try:
        return dt.datetime.fromisoformat(str(stamp)).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def identity(row):
    return row["instance"], row["sessionId"]


class History:
    # Each incompatible schema uses a separate file. A rollback can open its
    # previous version without touching the newer database.
    def __init__(self, directory):
        self.path = Path(directory) / "history-v1.sqlite3"

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=0.1)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            db.close()
            raise sqlite3.DatabaseError("Incompatible history schema")
        if version == 0:
            db.execute("""CREATE TABLE IF NOT EXISTS chats (
                instance TEXT, sessionId TEXT, title TEXT, cwd TEXT, updatedAt TEXT,
                PRIMARY KEY(instance,sessionId))""")
            db.execute("PRAGMA user_version=1")
        db.row_factory = sqlite3.Row
        return db

    def recent(self):
        with closing(self._open()) as db:
            return [dict(r) for r in db.execute(
                "SELECT * FROM chats ORDER BY updatedAt DESC,instance,sessionId")]

    def merge(self, instance, rows):
        def entries():
            for row in rows:
                if not isinstance(row, dict):
                    continue
                sid = row.get("sessionId")
                if not isinstance(sid, str) or not sid:
                    continue
                title, cwd = row.get("title"), row.get("cwd")
                stamp = local_time(row.get("updatedAt"))
                yield (instance, sid, title[:512] if isinstance(title, str) and title else None,
                       cwd if isinstance(cwd, str) and Path(cwd).is_absolute() else None,
                       stamp.astimezone(dt.timezone.utc).isoformat() if stamp else "")
        with closing(self._open()) as db, db:
            db.executemany("""INSERT INTO chats VALUES (?,?,?,?,?)
                ON CONFLICT(instance,sessionId) DO UPDATE SET
                title=COALESCE(excluded.title,chats.title),
                cwd=COALESCE(chats.cwd,excluded.cwd),
                updatedAt=MAX(chats.updatedAt,excluded.updatedAt)""", entries())
