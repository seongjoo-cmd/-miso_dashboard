import unittest

from cti import attribution, ingest
from cti.db import connect


def rec(fid, agent, phone, stamp, ms=60000):
    return {"id": fid, "agent": agent, "name": f"통화 녹음 {phone}_{stamp}.mp4", "size": 1000, "durationMs": ms}


class AttributionTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.hk = ingest.hash_key(self.conn)
        self.key = ingest.customer_key(self.hk, ingest.parse_phone("010-1111-2222")[0])
        self.key2 = ingest.customer_key(self.hk, ingest.parse_phone("010-3333-4444")[0])

    def tearDown(self):
        self.conn.close()

    def agent(self, name):
        return self.conn.execute("SELECT id FROM agents WHERE name = ?", (name,)).fetchone()[0]

    def deal(self, deal_id, at, *keys):
        for k in keys:
            self.conn.execute("INSERT INTO hubspot_deals(deal_id, customer_key, contracted_at) VALUES (?, ?, ?)",
                              (deal_id, k, at))

    def sms(self, agent, key, at, box=2):
        self.conn.execute("INSERT INTO messages(agent_id, customer_key, sent_at, box, kind) VALUES (?, ?, ?, ?, 'sms')",
                          (self.agent(agent), key, at, box))

    def result(self, deal_id="d1"):
        return self.conn.execute("SELECT * FROM deal_attribution WHERE deal_id = ?", (deal_id,)).fetchone()

    def test_last_connected_call_wins(self):
        ingest.ingest_records(self.conn, [
            rec("f1", "김민지", "010-1111-2222", "261001_090000"),
            rec("f2", "이서준", "010-1111-2222", "261010_090000"),
        ])
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        attribution.recompute(self.conn)
        r = self.result()
        self.assertEqual((r["agent_id"], r["basis"]), (self.agent("이서준"), "call"))
        self.assertAlmostEqual(r["gap_days"], 2.125, places=1)

    def test_unconnected_call_and_later_touch_are_ignored(self):
        ingest.ingest_records(self.conn, [
            rec("f1", "김민지", "010-1111-2222", "261001_090000"),
            rec("f2", "이서준", "010-1111-2222", "261010_090000", ms=0),   # 안 받은 통화
            rec("f3", "박지우", "010-1111-2222", "261020_090000"),         # 계약 뒤 통화
        ])
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        attribution.recompute(self.conn)
        self.assertEqual(self.result()["agent_id"], self.agent("김민지"))

    def test_outbound_sms_counts_but_received_does_not(self):
        ingest.ingest_records(self.conn, [rec("f1", "김민지", "010-1111-2222", "261001_090000"),
                                          rec("f2", "이서준", "010-9999-0000", "261002_090000"),
                                          rec("f3", "박지우", "010-9999-0001", "261002_090000")])
        self.sms("이서준", self.key, "2026-10-05 10:00:00", box=2)
        self.sms("박지우", self.key, "2026-10-08 10:00:00", box=1)  # 받은 문자
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        attribution.recompute(self.conn)
        r = self.result()
        self.assertEqual((r["agent_id"], r["basis"]), (self.agent("이서준"), "sms"))

    def test_call_beats_sms_at_same_time(self):
        ingest.ingest_records(self.conn, [rec("f1", "김민지", "010-1111-2222", "261010_090000"),
                                          rec("f2", "이서준", "010-9999-0000", "261002_090000")])
        self.sms("이서준", self.key, "2026-10-10 09:00:00")
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        attribution.recompute(self.conn)
        r = self.result()
        self.assertEqual((r["agent_id"], r["basis"]), (self.agent("김민지"), "call"))

    def test_any_number_of_the_deal_counts(self):
        ingest.ingest_records(self.conn, [rec("f1", "김민지", "010-3333-4444", "261010_090000")])
        self.deal("d1", "2026-10-12 12:00:00", self.key, self.key2)
        attribution.recompute(self.conn)
        r = self.result()
        self.assertEqual((r["agent_id"], r["customer_key"]), (self.agent("김민지"), self.key2))

    def test_no_touch_and_install(self):
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        self.conn.execute("INSERT INTO install_status(order_ref, customer_key, status, opened_at, first_seen, last_seen) "
                          "VALUES ('o1', ?, '설치완료', '2026-10-20 10:00:00', '2026-10-21 00:00:00', '2026-10-21 00:00:00')",
                          (self.key,))
        out = attribution.recompute(self.conn)
        r = self.result()
        self.assertEqual((r["agent_id"], r["basis"], r["gap_days"]), (None, "none", None))
        self.assertEqual(r["installed_at"], "2026-10-20 10:00:00")
        self.assertEqual(out, {"deals": 1, "call": 0, "sms": 0, "none": 1})

    def test_recompute_updates_in_place(self):
        ingest.ingest_records(self.conn, [rec("f1", "김민지", "010-1111-2222", "261010_090000")])
        self.deal("d1", "2026-10-12 12:00:00", self.key)
        attribution.recompute(self.conn)
        ingest.ingest_records(self.conn, [rec("f2", "이서준", "010-1111-2222", "261011_090000")])
        attribution.recompute(self.conn)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deal_attribution").fetchone()[0], 1)
        self.assertEqual(self.result()["agent_id"], self.agent("이서준"))


if __name__ == "__main__":
    unittest.main()
