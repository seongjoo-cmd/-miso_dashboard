import unittest
from datetime import datetime

from cti import baekmega
from cti.db import connect
from scripts import build_agent_master as m


def rec(ref, agent, ordered):
    return {"접수번호": ref, "진행상황": "접수완료", "휴대폰": "010-1111-2222", "담당자명": agent, "접수일자": ordered}


class AgentMasterTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        baekmega.ingest_records(self.conn, [
            rec("1", "현역", datetime(2026, 11, 28)), rec("2", "퇴사한사람", datetime(2026, 7, 1)),
            rec("3", "미소_마스터", datetime(2026, 11, 28)), rec("4", "현역", datetime(2026, 11, 1))])
        self.folders = {"현역": "현역", "새사람": "새사람", "퇴사자": "퇴사자", "정하나_테스트": "정하나_테스트"}
        self.today = datetime(2026, 11, 30)

    def tearDown(self):
        self.conn.close()

    def test_plan(self):
        rows = {r["name"]: r for r in m.plan(self.conn, self.folders, self.today)}
        self.assertEqual(sorted(rows), ["새사람", "퇴사한사람", "현역"])   # 마스터·퇴사자·테스트 제외
        self.assertEqual([rows[n]["active"] for n in ("현역", "새사람", "퇴사한사람")], [1, 1, 0])

    def test_apply_links_orders_and_is_repeatable(self):
        rows = m.plan(self.conn, self.folders, self.today)
        out = m.apply(self.conn, rows)
        self.assertEqual((out["added"], out["linked_names"]), (3, 2))
        linked = self.conn.execute("SELECT COUNT(*) FROM install_status WHERE agent_id IS NOT NULL").fetchone()[0]
        self.assertEqual(linked, 3)  # 현역 2건 + 퇴사한사람 1건(마스터는 제외)
        again = m.apply(self.conn, rows)
        self.assertEqual((again["added"], again["updated"]), (0, 3))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
