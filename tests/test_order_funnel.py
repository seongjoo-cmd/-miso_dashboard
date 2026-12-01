import unittest
from datetime import datetime

from cti import attribution, baekmega, ingest
from cti.db import connect


def call(fid, agent, phone, stamp, ms=60000):
    return {"id": fid, "agent": agent, "name": f"통화 녹음 {phone}_{stamp}.mp4", "size": 1000, "durationMs": ms}


def order(ref, agent, ordered, phone="010-1111-2222", **kw):
    r = {"접수번호": ref, "진행상황": "접수완료", "휴대폰": phone, "담당자명": agent, "접수일자": ordered,
         "개통일자": None, "환수일자": None}
    r.update(kw)
    return r


class OrderFunnelTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        for n in ("김민지", "이서준"):
            self.conn.execute("INSERT INTO agents(name, sync_dir) VALUES (?, ?)", (n, n))
        self.aid = {r["name"]: r["id"] for r in self.conn.execute("SELECT id, name FROM agents")}

    def tearDown(self):
        self.conn.close()

    def row(self, ref="o1"):
        return self.conn.execute("SELECT * FROM order_funnel WHERE order_ref = ?", (ref,)).fetchone()

    def test_counts_before_order_only(self):
        ingest.ingest_records(self.conn, [
            call("f1", "김민지", "010-1111-2222", "261001_090000", 60000),
            call("f2", "김민지", "010-1111-2222", "261002_100000", 120000),
            call("f3", "김민지", "010-1111-2222", "261003_090000", 30000),   # 접수 뒤 통화
            call("f4", "김민지", "010-1111-2222", "261001_080000", 0),        # 안 받은 통화(통화시간 0)
        ])
        baekmega.ingest_records(self.conn, [order("o1", "김민지", datetime(2026, 10, 2, 12, 0),
                                                  개통일자=datetime(2026, 10, 5, 12, 0))])
        r = self.row()
        self.assertEqual((r["calls_before"], r["talk_sec_before"], r["first_call_at"]),
                         (2, 180, "2026-10-01 09:00:00"))
        self.assertEqual((r["days_order_to_open"], r["agents_involved"], r["agent_id"]), (3.0, 1, self.aid["김민지"]))
        self.assertAlmostEqual(r["days_first_call_to_order"], 1.12, places=2)

    def test_last_touch_and_agent_match(self):
        ingest.ingest_records(self.conn, [call("f1", "이서준", "010-1111-2222", "261001_090000"),
                                          call("f2", "김민지", "010-1111-2222", "261002_090000")])
        self.conn.execute("INSERT INTO messages(agent_id, customer_key, sent_at, box, kind) VALUES (?, ?, '2026-10-02 11:00:00', 2, 'sms')",
                          (self.aid["이서준"], ingest.customer_key(ingest.hash_key(self.conn), "01011112222")))
        baekmega.ingest_records(self.conn, [order("o1", "김민지", datetime(2026, 10, 2, 12, 0))])
        r = self.row()
        # 마지막 접촉은 11시 문자(이서준) → 담당자(김민지)와 다르다
        self.assertEqual((r["last_touch_agent_id"], r["last_touch_basis"], r["agent_matches"], r["sms_sent_before"],
                          r["agents_involved"]), (self.aid["이서준"], "sms", 0, 1, 2))

    def test_links_latest_deal_created_before_order(self):
        hk = ingest.hash_key(self.conn)
        key = ingest.customer_key(hk, "01011112222")
        for deal, created, src, typ in [("d_old", "2026-09-01 10:00:00", "Customer_Internet_Self", "self"),
                                        ("d_new", "2026-10-01 10:00:00", "deepclean-rfq", "cross"),
                                        ("d_after", "2026-10-05 10:00:00", "Internet_manual_Retention", "retention")]:
            self.conn.execute("INSERT INTO hubspot_deals(deal_id, customer_key, created_at, deal_source, lead_type) VALUES (?, ?, ?, ?, ?)",
                              (deal, key, created, src, typ))
        baekmega.ingest_records(self.conn, [order("o1", "김민지", datetime(2026, 10, 2, 12, 0))])
        r = self.row()
        self.assertEqual((r["deal_id"], r["deal_source"], r["lead_type"]), ("d_new", "deepclean-rfq", "cross"))   # 접수 뒤 딜은 제외, 가장 최근 것
        baekmega.ingest_records(self.conn, [order("o2", "김민지", datetime(2026, 8, 1, 12, 0), phone="010-9999-0000")])
        self.assertIsNone(self.row("o2")["lead_type"])                                                          # 딜이 없으면 NULL

    def test_no_touch_and_attempts(self):
        baekmega.ingest_records(self.conn, [order("o1", "김민지", datetime(2026, 10, 2, 12, 0))])
        r = self.row()
        self.assertEqual((r["calls_before"], r["last_touch_agent_id"], r["agent_matches"], r["attempts_logged"]),
                         (0, None, None, None))   # 담당자의 콜로그가 없으면 시도 수는 모른다(NULL)
        k = ingest.customer_key(ingest.hash_key(self.conn), "01011112222")
        for t, d in (("2026-10-01 09:00:00", 0), ("2026-10-01 10:00:00", 50), ("2026-10-03 09:00:00", 0)):
            self.conn.execute("INSERT INTO call_log(agent_id, customer_key, started_at, duration_sec, call_type) VALUES (?, ?, ?, ?, 2)",
                              (self.aid["김민지"], k, t, d))
        attribution.recompute_orders(self.conn)
        self.assertEqual(self.row()["attempts_logged"], 2)   # 접수 전 2번(안 받은 것 포함), 접수 뒤 1번은 제외

    def test_alt_number_and_rerun(self):
        ingest.ingest_records(self.conn, [call("f1", "김민지", "010-9999-8888", "261001_090000")])
        baekmega.ingest_records(self.conn, [order("o1", "김민지", datetime(2026, 10, 2), 연락처="010-9999-8888")])
        self.assertEqual(self.row()["calls_before"], 1)   # 휴대폰이 아니라 연락처 번호로 통화한 고객
        attribution.recompute_orders(self.conn)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM order_funnel").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
