from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import os
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gnopilot.history import History, identity, local_time


class Metadata(unittest.TestCase):
    def test_instances_and_import(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(d)
            data = dict(sessionId="same", title="Old", cwd="/original", text="private prompt")
            h.merge("hermes", [data])
            h.merge("agy", [data])
            h.merge("hermes", [dict(data, title="Updated", cwd="/another"), None, {}])
            rows = {identity(r): r for r in h.recent()}
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows["hermes", "same"]["cwd"], "/original")
            self.assertEqual(rows["hermes", "same"]["title"], "Updated")
            self.assertEqual(rows["agy", "same"]["title"], "Old")
            self.assertNotIn(b"private prompt", h.path.read_bytes())
            self.assertEqual(h.path.stat().st_mode & 0o777, 0o600)
            db = sqlite3.connect(h.path)
            db.execute("PRAGMA user_version=2")
            db.close()
            with self.assertRaises(sqlite3.DatabaseError):
                h.merge("agy", [data])

    def test_midnight(self):
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, TZ="Asia/Kolkata"):
            time.tzset()
            self.assertEqual(str(local_time("2026-12-19T23:00:00Z").date()), "2026-12-20")
            self.assertIsNone(local_time("broken"))
