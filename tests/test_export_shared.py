import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cti import ingest
from cti.db import connect
from scripts import export_shared_db as E


class ExportSharedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self.tmp.name, "src.db")
        self.out = os.path.join(self.tmp.name, "share", "out.db")
        c = connect(self.src)
        ingest.ingest_records(c, [{"id": "local:김민지/통화 녹음 010-1111-2222_261001_090000.m4a", "agent": "김민지",
                                   "name": "통화 녹음 010-1111-2222_261001_090000.m4a", "size": 1000, "durationMs": 60000}])
        c.execute("INSERT INTO messages(agent_id, customer_key, customer_phone, customer_masked, sent_at, box, kind) "
                  "VALUES (1, 'abc', '010-1111-2222', '010-****-2222', '2026-10-01 09:00:00', 2, 'sms')")
        c.execute("INSERT INTO users(username, password_hash, role) VALUES ('admin', 'x', 'admin')")
        c.commit()
        self.key = ingest.hash_key(c).decode()
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_scrubbed_copy(self):
        r = E.export(self.src, self.out)
        d = sqlite3.connect(self.out)
        self.assertEqual(d.execute("SELECT COUNT(*) FROM calls WHERE customer_phone IS NOT NULL OR drive_file_id IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(d.execute("SELECT COUNT(*) FROM messages WHERE customer_phone IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(d.execute("SELECT customer_masked FROM messages").fetchone()[0], "010-****-2222")   # 가린 번호는 남는다
        self.assertEqual(d.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)                          # 분석 데이터는 그대로
        names = {t for (t,) in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"users", "sessions", "backups"}.isdisjoint(names))
        keys = {k for (k,) in d.execute("SELECT key FROM settings")}
        self.assertNotIn("customer_hash_key", keys)
        raw = Path(self.out).read_bytes()
        self.assertNotIn(self.key.encode(), raw)               # 비밀키 값이 파일 어디에도 없다
        self.assertNotIn("010-1111-2222".encode(), raw)        # 번호 원문도 없다
        d.close()
        self.assertIn("calls", r["tables"])

    def test_empty_hubspot_tables_are_left_out_until_filled(self):
        E.export(self.src, self.out)
        names = {t for (t,) in sqlite3.connect(self.out).execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"hubspot_deals", "hubspot_contracts", "deal_attribution"}.isdisjoint(names))
        c = sqlite3.connect(self.src)
        c.execute("INSERT INTO hubspot_contracts(customer_key, deal_id) VALUES ('k', 'd1')")   # 채워지면 다시 들어온다
        c.commit(); c.close()
        E.export(self.src, self.out)
        names = {t for (t,) in sqlite3.connect(self.out).execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("hubspot_contracts", names)
        self.assertNotIn("hubspot_deals", names)

    def test_refuses_when_a_number_hides_in_another_column(self):
        c = sqlite3.connect(self.src)
        c.execute("UPDATE agents SET name = '김민지 010-9999-8888'")   # 예상 못 한 열에 번호가 섞임
        c.commit()
        c.close()
        with self.assertRaises(E.LeakError):
            E.export(self.src, self.out)
        self.assertFalse(os.path.exists(self.out))                    # 실패하면 파일을 남기지 않는다


if __name__ == "__main__":
    unittest.main()
