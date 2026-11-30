import unittest

from cti import afterwork, ingest
from cti.db import connect, set_setting


def call(fid, agent, stamp, ms=60000, phone="010-1111-2222"):
    return {"id": fid, "agent": agent, "name": f"통화 녹음 {phone}_{stamp}.mp4", "size": 1000, "durationMs": ms}


class AfterWorkTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        # 김민지: 10-01 09:00 통화(60초 → 09:01 종료)
        ingest.ingest_records(self.conn, [call("f1", "김민지", "261001_090000"),
                                          call("f2", "이서준", "261001_090000", phone="010-3333-4444")])
        self.a = {r["name"]: r["id"] for r in self.conn.execute("SELECT id, name FROM agents")}
        self.k = ingest.customer_key(ingest.hash_key(self.conn), "01011112222")

    def tearDown(self):
        self.conn.close()

    def sms(self, agent, at, key=None, box=2):
        self.conn.execute("INSERT INTO messages(agent_id, customer_key, sent_at, box, kind) VALUES (?, ?, ?, ?, 'sms')",
                          (self.a[agent], key or self.k, at, box))

    def links(self):
        return {r["started_at"][11:19]: (r["link"], r["gap_sec"]) for r in
                self.conn.execute("SELECT * FROM after_work ORDER BY started_at")}

    def test_window_split(self):
        self.sms("김민지", "2026-10-01 09:03:00")           # 종료 2분 뒤 → 통화연계
        self.sms("김민지", "2026-10-01 09:16:00")           # 15분 뒤 → 통화연계(경계 포함)
        self.sms("김민지", "2026-10-01 09:16:01")           # 15분 1초 뒤 → 단독
        self.sms("김민지", "2026-10-02 12:00:00")           # 하루 넘게 지남 → 단독, 간격 없음
        self.sms("김민지", "2026-10-01 08:59:00")           # 통화 전 → 단독
        self.sms("김민지", "2026-10-01 09:05:00", box=1)     # 받은 문자는 후처리가 아님
        out = afterwork.recompute(self.conn)
        self.assertEqual((out["통화연계"], out["단독"], out["window_min"]), (2, 3, 15))   # 보낸 문자 5건
        got = self.links()
        self.assertEqual(got["09:03:00"], ("통화연계", 120))
        self.assertEqual(got["09:16:00"], ("통화연계", 900))      # 정확히 15분은 포함
        self.assertEqual(got["09:16:01"], ("단독", 901))
        self.assertEqual(got["08:59:00"], ("단독", None))         # 통화 전
        self.assertEqual(got["12:00:00"], ("단독", None))         # 하루 넘게 지남

    def test_other_agent_call_does_not_count_and_setting_changes_result(self):
        self.sms("이서준", "2026-10-01 09:03:00")   # 고객이 다른 상담원 통화 → 이서준의 통화 없음
        self.sms("김민지", "2026-10-01 09:31:00")   # 종료 30분 뒤
        afterwork.recompute(self.conn)
        self.assertEqual({v[0] for v in self.links().values()}, {"단독"})
        set_setting(self.conn, "after_work_window_min", "30")
        out = afterwork.recompute(self.conn)          # 설정을 바꿔 다시 계산
        self.assertEqual((out["통화연계"], out["window_min"]), (1, 30))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM after_work").fetchone()[0], 2)  # 중복 없이 갈아끼움


if __name__ == "__main__":
    unittest.main()
