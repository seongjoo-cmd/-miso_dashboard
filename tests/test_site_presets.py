import json
import tempfile
import unittest
from pathlib import Path

from cti import afterwork, attribution, baekmega, customers, ingest
from cti.db import connect

try:
    import duckdb
except ImportError:  # duckdb 가 없으면 건너뜀 (pip install duckdb)
    duckdb = None

ROOT = Path(__file__).resolve().parent.parent


@unittest.skipIf(duckdb is None, "duckdb 없음")
class SitePresetsTest(unittest.TestCase):
    def test_every_preset_runs_on_exported_parquet(self):
        from datetime import datetime
        from scripts import export_parquet, export_shared_db
        with tempfile.TemporaryDirectory() as t:
            src = str(Path(t) / "src.db")
            c = connect(src)
            ingest.ingest_records(c, [{"id": "f1", "agent": "김민지", "name": "통화 녹음 010-1111-2222_261101_090000.mp4",
                                       "size": 1000, "durationMs": 60000}])
            c.execute("INSERT INTO messages(agent_id, customer_key, customer_phone, sent_at, box, kind) "
                      "VALUES (1, ?, '010-1111-2222', '2026-11-01 09:02:00', 2, 'sms')",
                      (ingest.customer_key(ingest.hash_key(c), "01011112222"),))
            c.execute("INSERT INTO call_log(agent_id, customer_key, started_at, duration_sec, call_type) VALUES (1, 'x', '2026-11-01 10:00:00', 30, 2)")
            baekmega.ingest_records(c, [{"접수번호": "o1", "진행상황": "접수완료", "휴대폰": "010-1111-2222",
                                         "담당자명": "김민지", "접수일자": datetime(2026, 11, 2, 12, 0)}])
            customers.rebuild(c)
            afterwork.recompute(c)
            attribution.recompute_orders(c)
            c.commit()
            c.close()
            share, out = str(Path(t) / "share.db"), str(Path(t) / "pq")
            export_shared_db.export(src, share)
            import sys
            argv, sys.argv = sys.argv, ["x", "--src", share, "--out", out]
            try:
                self.assertEqual(export_parquet.main(), 0)
            finally:
                sys.argv = argv
            db = duckdb.connect()
            for tname in json.load(open(Path(out) / "manifest.json"))["tables"]:
                db.execute(f"CREATE VIEW {tname} AS SELECT * FROM read_parquet('{out}/{tname}.parquet')")
            for p in json.load(open(ROOT / "site" / "presets.json")):
                sql = p["sql"]
                for prm in p["params"]:
                    sql = sql.replace("{{" + prm["key"] + "}}", prm["default"])
                with self.subTest(preset=p["id"]):
                    db.execute(sql).fetchall()      # 오류 없이 실행되면 통과(열 이름·표 이름이 맞다는 뜻)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE customer_phone IS NOT NULL").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
