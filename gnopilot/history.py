"""Local chat metadata. Never cache messages, drafts or credentials."""
import datetime as dt
import os
from pathlib import Path
import sqlite3
from contextlib import closing

from .spaces import chat_title, normalize_space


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
        self._schema_ino = None

    def _open(self):
        try:
            st = self.path.stat()
            ino = (st.st_dev, st.st_ino)
        except OSError:
            ino = None
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
            self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5.0)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            db.close()
            raise sqlite3.DatabaseError("Incompatible history schema")
        if version == 0:
            db.execute("""CREATE TABLE IF NOT EXISTS chats (
                instance TEXT, sessionId TEXT, title TEXT, cwd TEXT, updatedAt TEXT,
                PRIMARY KEY(instance,sessionId))""")
            db.execute("PRAGMA user_version=1")
            self._schema_ino = None
        if ino is None or self._schema_ino != ino:
            has_spaces = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_spaces'"
            ).fetchone()
            if not has_spaces:
                db.execute("""CREATE TABLE IF NOT EXISTS chat_spaces (
                    instance TEXT, sessionId TEXT, space TEXT,
                    PRIMARY KEY(instance,sessionId))""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_workspaces (
                instance TEXT, sessionId TEXT, workspace TEXT NOT NULL,
                PRIMARY KEY(instance,sessionId))""")
            try:
                st = self.path.stat()
                self._schema_ino = (st.st_dev, st.st_ino)
            except OSError:
                self._schema_ino = None
        db.row_factory = sqlite3.Row
        return db

    def recent(self):
        with closing(self._open()) as db:
            return [{**r, "title": chat_title(r["title"])} for r in db.execute(
                """SELECT c.instance, c.sessionId, c.title, c.cwd, c.updatedAt, s.space, w.workspace
                   FROM chats c
                   LEFT JOIN chat_spaces s
                     ON c.instance = s.instance AND c.sessionId = s.sessionId
                   LEFT JOIN chat_workspaces w
                     ON w.instance = c.instance AND w.sessionId = c.sessionId
                   ORDER BY c.updatedAt DESC, c.instance, c.sessionId""")]

    def set_workspace(self, instance, session_id, path):
        """Save the agent's project separately from the provider's session startup directory."""
        with closing(self._open()) as db, db:
            db.execute(
                """INSERT INTO chat_workspaces(instance, sessionId, workspace) VALUES (?, ?, ?)
                   ON CONFLICT(instance, sessionId) DO UPDATE SET workspace=excluded.workspace""",
                (instance, session_id, str(path)),
            )

    def set_space(self, instance, session_id, space):
        """Persist or clear the space assignment for a single conversation."""
        if not instance or not session_id:
            return
        norm = normalize_space(space) if space else None
        with closing(self._open()) as db, db:
            if norm:
                db.execute(
                    """INSERT INTO chat_spaces (instance, sessionId, space) VALUES (?, ?, ?)
                       ON CONFLICT(instance, sessionId) DO UPDATE SET space=excluded.space""",
                    (instance, session_id, norm),
                )
            else:
                db.execute(
                    "DELETE FROM chat_spaces WHERE instance=? AND sessionId=?",
                    (instance, session_id),
                )

    def merge(self, instance, rows):
        rows = list(rows)
        def entries():
            for row in rows:
                if not isinstance(row, dict):
                    continue
                sid = row.get("sessionId")
                if not isinstance(sid, str) or not sid:
                    continue
                title, cwd = row.get("title"), row.get("cwd")
                stamp = local_time(row.get("updatedAt"))
                yield (instance, sid, chat_title(title),
                       cwd if isinstance(cwd, str) and Path(cwd).is_absolute() else None,
                       stamp.astimezone(dt.timezone.utc).isoformat() if stamp else "")
        with closing(self._open()) as db, db:
            db.executemany("""INSERT INTO chats VALUES (?,?,?,?,?)
                ON CONFLICT(instance,sessionId) DO UPDATE SET
                title=COALESCE(excluded.title,chats.title),
                cwd=COALESCE(chats.cwd,excluded.cwd),
                updatedAt=MAX(chats.updatedAt,excluded.updatedAt)""", entries())
            space_rows = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                sid = row.get("sessionId")
                norm = normalize_space(row.get("space"))
                if isinstance(sid, str) and sid and norm:
                    space_rows.append((instance, sid, norm))
            if space_rows:
                db.executemany(
                    """INSERT INTO chat_spaces (instance, sessionId, space) VALUES (?, ?, ?)
                       ON CONFLICT(instance, sessionId) DO UPDATE SET
                       space=COALESCE(chat_spaces.space, excluded.space)""",
                    space_rows,
                )
