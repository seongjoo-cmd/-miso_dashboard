import unittest
from datetime import datetime

from cti import baekmega, ingest
from cti.db import connect
from scripts import build_agent_master as bm
from scripts import load_agent_roster as R

LEAVERS = """이름 직책 팀 입사일 퇴사일
홍길동 Agent Cross 25.03.17 25.09.07
이영희 Agent Self 26.03.16
박철수 SV 관리자 26.05.04 ??
최민수 Agent Self 25.05.26 M10591
정수진 Agent Self 26.01.12
강하늘 SEM 관리자 25.05.19 26.06.30
윤서연 Agent Self 26.07.07 26.10.16
없는사람 Agent Self 25.01.01 25.02.01
"""
CURRENT = """이름 팀 직책 팀 팀 입사일
정수진 Retention Agent Retention Retention 26.06.22
강하늘 관리자 SEM 관리자 관리자 26.08.03
한지민 Self Agent Self Self 25.03.31
조현우 관리자 SOM 관리자 관리자 26.10.06
"""


def call(fid, agent, stamp):
    return {"id": fid, "agent": agent, "name": f"통화 녹음 010-1111-2222_{stamp}.mp4", "size": 1000, "durationMs": 60000}


class RosterTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        for n in ("이영희", "박철수", "최민수", "정수진", "강하늘", "윤서연", "한지민", "조현우", "이름만있는사람"):
            self.conn.execute("INSERT INTO agents(name, sync_dir, active) VALUES (?, ?, 1)", (n, n))
        ingest.ingest_records(self.conn, [call("f1", "이영희", "260505_090000"), call("f2", "이영희", "260520_090000"),
                                          call("f3", "최민수", "250501_090000")])   # 최민수는 입사일보다 앞선 녹취만 있음
        self.today = datetime(2026, 11, 30)
        rows = R.parse_roster(LEAVERS, "leavers") + R.parse_roster(CURRENT, "current")
        self.rep = R.apply(self.conn, rows, self.today)

    def tearDown(self):
        self.conn.close()

    def agent(self, name):
        return self.conn.execute("SELECT * FROM agents WHERE name = ?", (name,)).fetchone()

    def test_parse(self):
        rows = R.parse_roster(LEAVERS, "leavers")
        self.assertEqual((rows[0]["role"], rows[0]["team"], rows[0]["hire"], rows[0]["leave"]), ("Agent", "Cross", "2025-03-17", "2025-09-07"))
        self.assertEqual(R.parse_roster(CURRENT, "current")[0]["team"], "Retention")   # 재직자는 팀, 직책 순서
        self.assertEqual(R.parse_roster("서지훈 intern 관리자 25.12.08 26.03.13", "leavers")[0]["role"], "Intern")

    def test_given_leave_date_and_estimates(self):
        a = self.agent("윤서연")
        self.assertEqual((a["leave_date"], a["leave_basis"], a["employment_status"], a["active"]), ("2026-10-16", "입력", "퇴사", 0))
        b = self.agent("이영희")                               # 퇴사일 빈칸 → 마지막 녹취일
        self.assertEqual((b["leave_date"], b["leave_basis"], b["active"]), ("2026-05-20", "마지막 녹취로 추정", 0))

    def test_no_recording_falls_back_to_last_order(self):
        baekmega.ingest_records(self.conn, [{"접수번호": "o9", "진행상황": "접수완료", "휴대폰": "010-7777-8888", "담당자명": "박철수",
                                             "접수일자": datetime(2026, 10, 26, 13, 17)}])   # 녹취는 없고 접수만 있음
        R.apply(self.conn, R.parse_roster(LEAVERS, "leavers") + R.parse_roster(CURRENT, "current"), self.today)
        a = self.agent("박철수")
        self.assertEqual((a["leave_date"], a["leave_basis"], a["active"]), ("2026-10-26", "마지막 접수로 추정", 0))

    def test_unknown_leave_stays_blank_and_inactive(self):
        for name in ("박철수", "최민수"):                      # '??', 'M10591'. 녹취(입사 전)·접수 모두 근거가 안 됨
            a = self.agent(name)
            self.assertEqual((a["leave_date"], a["leave_basis"], a["employment_status"], a["active"]), (None, "미상", "퇴사", 0), name)
        self.assertIn("최민수: 'M10591'", self.rep["bad_leave"])

    def test_rehired_keeps_both_stints_and_latest_counts(self):
        a = self.agent("정수진")
        self.assertEqual((a["hire_date"], a["team"], a["employment_status"], a["active"]), ("2026-06-22", "Retention", "재직", 1))
        st = self.conn.execute("SELECT hire_date, leave_date, leave_basis FROM agent_stints WHERE agent_id = ? ORDER BY hire_date", (a["id"],)).fetchall()
        self.assertEqual([tuple(x) for x in st], [("2026-01-12", "2026-06-21", "재입사 전날로 가정"), ("2026-06-22", None, None)])
        self.assertIn("정수진", self.rep["rehired"])

    def test_manager_active_only_with_recent_orders(self):
        self.assertEqual(self.agent("조현우")["active"], 0)     # 재직이지만 SOM 이고 최근 접수 없음
        baekmega.ingest_records(self.conn, [{"접수번호": "o1", "진행상황": "접수완료", "휴대폰": "010-3333-4444",
                                             "담당자명": "강하늘", "접수일자": datetime(2026, 11, 19)}])
        R.apply(self.conn, R.parse_roster(CURRENT, "current"), self.today)
        self.assertEqual(self.agent("강하늘")["active"], 1)     # SEM 이지만 최근 접수가 있음

    def test_reports_names_without_data_and_missing_from_roster(self):
        self.assertIn("없는사람", self.rep["not_in_data"])
        self.assertEqual(self.rep["no_roster"], ["이름만있는사람"])

    def test_master_rebuild_keeps_left_agents_inactive(self):
        baekmega.ingest_records(self.conn, [{"접수번호": "o2", "진행상황": "접수완료", "휴대폰": "010-5555-6666",
                                             "담당자명": "윤서연", "접수일자": datetime.now()}])
        rows = {r["name"]: r for r in bm.plan(self.conn, {"윤서연": "윤서연"})}
        self.assertEqual(rows["윤서연"]["active"], 0)


if __name__ == "__main__":
    unittest.main()
