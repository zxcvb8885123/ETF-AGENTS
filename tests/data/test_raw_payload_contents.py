"""raw_payloads 拆表：每次抓取一列紀錄，內文依內容雜湊只存一份；讀取端遺失或不符一律失敗。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from etf_agent.data import MarketDataDatabase
from etf_agent.data.database import (
    FOREIGN_KEY_INDEXES_SCHEMA_VERSION,
    RAW_PAYLOAD_CONTENTS_SCHEMA_VERSION,
    RawPayloadIntegrityError,
    payload_content_sha256,
)

FETCHED_AT = "2026-11-20T07:30:00+00:00"
LATER_FETCH = "2026-11-21T07:30:00+00:00"

LEGACY_SQL = """
CREATE TABLE schema_versions (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE collection_runs (
    run_id TEXT PRIMARY KEY, source TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    fetched_rows INTEGER NOT NULL DEFAULT 0, stored_rows INTEGER NOT NULL DEFAULT 0,
    warning_count INTEGER NOT NULL DEFAULT 0, error_message TEXT
);
CREATE TABLE raw_payloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES collection_runs(run_id),
    source TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
INSERT INTO collection_runs(run_id, source, started_at, status) VALUES ('r1', 'TWSE', '2026-11-20T07:30:00+00:00', 'success');
INSERT INTO raw_payloads(run_id, source, endpoint, fetched_at, sha256, payload_json)
VALUES ('r1', 'TWSE', 'https://a', '2026-11-20T07:30:00+00:00', 'source-sha-1', '{"a":1}');
INSERT INTO raw_payloads(run_id, source, endpoint, fetched_at, sha256, payload_json)
VALUES ('r1', 'TWSE', 'https://a', '2026-11-21T07:30:00+00:00', 'source-sha-1', '{"a":1}');
INSERT INTO raw_payloads(run_id, source, endpoint, fetched_at, sha256, payload_json)
VALUES ('r1', 'TWSE', 'https://b', '2026-11-21T07:31:00+00:00', 'source-sha-2', '{"b":2}');
"""


class RawPayloadContentsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "test.db"
        self.database = MarketDataDatabase(self.path)

    def tearDown(self):
        self.directory.cleanup()

    def seed_run(self, connection):
        connection.execute(
            "INSERT INTO collection_runs(run_id, source, started_at, status) VALUES ('r1', 'TWSE', ?, 'success')",
            (FETCHED_AT,),
        )

    def test_identical_payload_is_stored_once_but_every_fetch_is_kept(self):
        self.database.initialize()
        with self.database.connect() as connection:
            self.seed_run(connection)
            first = MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://a", FETCHED_AT, '{"a":1}')
            second = MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://a", LATER_FETCH, '{"a":1}')
            self.assertNotEqual(first, second)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_payloads").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_payload_contents").fetchone()[0], 1)
            fetch_times = [row[0] for row in connection.execute("SELECT fetched_at FROM raw_payloads ORDER BY id")]
            self.assertEqual(fetch_times, [FETCHED_AT, LATER_FETCH])
            self.assertEqual(MarketDataDatabase.read_raw_payload(connection, second), '{"a":1}')

    def test_source_sha256_can_differ_from_content_key(self):
        self.database.initialize()
        with self.database.connect() as connection:
            self.seed_run(connection)
            payload_id = MarketDataDatabase.insert_raw_payload(
                connection, "r1", "FINMIND", "https://f", FETCHED_AT, '{"raw":"x"}', sha256="source-口徑",
            )
            row = connection.execute(
                "SELECT sha256, content_sha256 FROM raw_payloads WHERE id = ?", (payload_id,)
            ).fetchone()
            self.assertEqual(row["sha256"], "source-口徑")
            self.assertEqual(row["content_sha256"], payload_content_sha256('{"raw":"x"}'))

    def test_missing_content_fails_closed(self):
        self.database.initialize()
        with self.database.connect() as connection:
            self.seed_run(connection)
            payload_id = MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://a", FETCHED_AT, "{}")
            connection.commit()
            connection.execute("PRAGMA foreign_keys = OFF")  # 模擬內容被外部刪除
            connection.execute("DELETE FROM raw_payload_contents")
            with self.assertRaises(RawPayloadIntegrityError):
                MarketDataDatabase.read_raw_payload(connection, payload_id)

    def test_unknown_id_fails_closed(self):
        self.database.initialize()
        with self.database.connect() as connection:
            with self.assertRaises(RawPayloadIntegrityError):
                MarketDataDatabase.read_raw_payload(connection, 999)

    def test_tampered_content_fails_closed(self):
        self.database.initialize()
        with self.database.connect() as connection:
            self.seed_run(connection)
            payload_id = MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://a", FETCHED_AT, "{}")
            connection.execute("UPDATE raw_payload_contents SET payload_json = '{\"forged\":1}'")
            with self.assertRaises(RawPayloadIntegrityError):
                MarketDataDatabase.read_raw_payload(connection, payload_id)

    def test_conflicting_stored_content_is_rejected_on_insert(self):
        self.database.initialize()
        with self.database.connect() as connection:
            self.seed_run(connection)
            connection.execute(
                "INSERT INTO raw_payload_contents(content_sha256, payload_json) VALUES (?, 'other')",
                (payload_content_sha256("{}"),),
            )
            with self.assertRaises(RawPayloadIntegrityError):
                MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://a", FETCHED_AT, "{}")

    def test_legacy_table_migrates_keeping_ids_and_fetch_fields(self):
        connection = sqlite3.connect(str(self.path))
        connection.executescript(LEGACY_SQL)
        legacy = connection.execute(
            "SELECT id, run_id, source, endpoint, fetched_at, sha256, payload_json FROM raw_payloads ORDER BY id"
        ).fetchall()
        connection.close()

        self.database.initialize()
        self.database.initialize()  # 可重複執行

        self.assertTrue(self.path.with_name(self.path.name + ".pre-raw-payload-contents-migration.bak").exists())
        with self.database.connect() as connection:
            self.assertFalse(MarketDataDatabase.raw_payloads_has_inline_payload(connection))
            migrated = connection.execute(
                "SELECT id, run_id, source, endpoint, fetched_at, sha256 FROM raw_payloads ORDER BY id"
            ).fetchall()
            self.assertEqual([tuple(row) for row in migrated], [row[:6] for row in legacy])
            for row in legacy:
                self.assertEqual(MarketDataDatabase.read_raw_payload(connection, row[0]), row[6])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_payload_contents").fetchone()[0], 2)
            versions = {row[0] for row in connection.execute("SELECT version FROM schema_versions")}
            self.assertIn(RAW_PAYLOAD_CONTENTS_SCHEMA_VERSION, versions)
            self.assertIn(FOREIGN_KEY_INDEXES_SCHEMA_VERSION, versions)
            new_id = MarketDataDatabase.insert_raw_payload(connection, "r1", "TWSE", "https://c", LATER_FETCH, "[]")
            self.assertGreater(new_id, legacy[-1][0])
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_foreign_key_child_columns_are_indexed(self):
        self.database.initialize()
        with self.database.connect() as connection:
            indexed = set()
            for table in ("raw_payloads", "daily_prices", "snapshot_documents", "source_documents"):
                for index in connection.execute("PRAGMA index_list(%s)" % table).fetchall():
                    first = connection.execute("PRAGMA index_info(%s)" % index["name"]).fetchone()
                    indexed.add((table, first["name"]))
            for expected in (
                ("raw_payloads", "run_id"),
                ("daily_prices", "raw_payload_id"),
                ("snapshot_documents", "document_id"),
                ("source_documents", "raw_payload_id"),
            ):
                self.assertIn(expected, indexed)


if __name__ == "__main__":
    unittest.main()
