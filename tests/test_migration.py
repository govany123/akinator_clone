import os
import shutil
import tempfile
import unittest

from engine import AkinatorEngine

BASE_DIR = os.path.dirname(os.path.dirname(__file__))
LEGACY_DB = os.path.join(BASE_DIR, "database_before_v2.db")


class LegacyMigrationTests(unittest.TestCase):
    def test_legacy_database_migrates_without_losing_rows(self):
        handle, db_path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        shutil.copy2(LEGACY_DB, db_path)
        engine = AkinatorEngine(db_path)
        try:
            columns = {row[1] for row in engine.conn.execute("PRAGMA table_info(weights)")}
            self.assertIn("state", columns)
            self.assertIsNotNone(engine.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_proposals'"
            ).fetchone())
            self.assertEqual(engine.conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 304)
            self.assertEqual(engine.conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0], 420)
            self.assertEqual(engine.conn.execute("SELECT COUNT(*) FROM weights").fetchone()[0], 127286)
            self.assertEqual(engine.conn.execute(
                "SELECT COUNT(*) FROM weights WHERE weight=0.5 AND state='unknown'"
            ).fetchone()[0], 109633)
            self.assertEqual(engine.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            engine.close()
            os.remove(db_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
