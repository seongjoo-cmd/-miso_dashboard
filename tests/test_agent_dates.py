import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from cti import baekmega
from cti.db import connect
from scripts import build_agent_master as bm
from scripts import load_agent_dates as L


class AgentDatesTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.conn.executemany("INSERT INTO agents(name, sync_dir, active) VALUES (?, ?, 1)", [("김민지", "김민지"), ("이서준", "이서준")])

    def tearDown(self):
        self.conn.close()

    def test_parse_date_formats(self):
        for text in ("2026-03-05", "2026.3.5", "2026/03/05", "2026. 3. 5.", "20260305", " 2026-03-05 "):
            self.assertEqual(L.parse_date(text), "2026-03-05", text)
        self.assertIsNone(L.parse_date(""))
        self.assertIsNone(L.parse_date(None))
        for bad in ("어제", "2026-02-30", "3/5"):
            with self.assertRaises(ValueError):
                L.parse_date(bad)

    def test_load_updates_and_reports_problems(self):
        out = L.load(self.conn, [
            {"이름": "김민지", "입사일": "2025.9.1", "퇴사일": ""},
            {"이름": "이서준", "입사일": "2024-01-02", "퇴사일": "2026-10-31"},
            {"이름": "없는사람", "입사일": "2026-01-01", "퇴사일": ""},
            {"이름": "김민지", "입사일": "2026-05-01", "퇴사일": "2026-01-01"},   # 퇴사일이 더 빠름
        ])
        self.assertEqual((out["updated"], out["not_found"], len(out["errors"])), (2, ["없는사람"], 1))
        got = {r["name"]: (r["hire_date"], r["leave_date"], r["active"]) for r in self.conn.execute("SELECT * FROM agents")}
        self.assertEqual(got["김민지"], ("2025-09-01", None, 1))
        self.assertEqual(got["이서준"], ("2024-01-02", "2026-10-31", 0))   # 퇴사일이 있으면 비활동

    def test_leave_date_keeps_agent_inactive_after_master_rebuild(self):
        baekmega.ingest_records(self.conn, [{"접수번호": "o1", "진행상황": "접수완료", "휴대폰": "010-1111-2222", "담당자명": "이서준",
                                             "접수일자": datetime.now()}])   # 최근 접수가 있어도
        L.load(self.conn, [{"이름": "이서준", "입사일": "2024-01-02", "퇴사일": "2026-10-31"}])
        rows = {r["name"]: r for r in bm.plan(self.conn, {"이서준": "이서준"})}
        self.assertEqual((rows["이서준"]["active"], rows["이서준"]["why"]), (0, "퇴사일이 입력됨"))

    def test_template_has_names_and_reference_columns(self):
        with tempfile.TemporaryDirectory() as t:
            path = str(Path(t) / "form.csv")
            self.assertEqual(L.write_template(self.conn, path), 2)
            head = open(path, encoding="utf-8-sig").readline().strip().split(",")
            self.assertEqual(head[:3], ["이름", "입사일", "퇴사일"])


if __name__ == "__main__":
    unittest.main()
