import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from runtime import storage

BASE = Path(__file__).resolve().parents[1]
MIGRATION = BASE / "domain" / "migrations" / "001_spot_checks.sql"

# A pre-migration lookup_sessions shape: no automatic-choice column, no spot tables.
LEGACY_LOOKUP = """
CREATE TABLE lookup_sessions(
    code TEXT PRIMARY KEY,
    accession TEXT NOT NULL,
    query TEXT NOT NULL,
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    version_digest TEXT NOT NULL,
    hits TEXT NOT NULL,
    selected_term TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


class MigrationTests(unittest.TestCase):
    def test_legacy_database_gains_spot_check_basis_and_tables(self):
        self.assertIn("auto_selected_term", MIGRATION.read_text(encoding="utf-8"))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.sqlite3"
            conn = sqlite3.connect(path)
            conn.execute(LEGACY_LOOKUP)
            conn.execute("CREATE TABLE service_metadata(name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO service_metadata VALUES ('schema:domain','applied')")
            conn.execute(
                "INSERT INTO lookup_sessions(code,accession,query,source_language,target_language,"
                "version_digest,hits,selected_term) VALUES ('LK-OLD','A','q','zh','en','d','[]','TERM-AIR')")
            conn.commit()
            conn.close()

            # First open applies the migration; a second open must not re-run it.
            with storage.transaction(path):
                pass
            with storage.transaction(path) as upgraded:
                columns = [row[1] for row in upgraded.execute("PRAGMA table_info(lookup_sessions)")]
                self.assertIn("auto_selected_term", columns)
                self.assertEqual(
                    upgraded.execute("SELECT auto_selected_term FROM lookup_sessions WHERE code='LK-OLD'")
                    .fetchone()[0], "TERM-AIR")
                tables = {row[0] for row in upgraded.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue(
                    {"spot_checks", "spot_reviews", "spot_adjudications", "spot_scores"} <= tables)
                applied = upgraded.execute(
                    "SELECT count(*) FROM service_metadata WHERE name='schema:001_spot_checks.sql'").fetchone()[0]
                self.assertEqual(applied, 1)
            with storage.transaction(path):
                pass


if __name__ == "__main__":
    unittest.main()
