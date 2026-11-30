import unittest
from datetime import datetime

from cti import attribution, baekmega, customers, ingest
from cti.db import connect


def call(fid, agent, phone, stamp):
    return {"id": fid, "agent": agent, "name": f"통화 녹음 {phone}_{stamp}.mp4", "size": 1000, "durationMs": 60000}


class CustomersTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.hk = ingest.hash_key(self.conn)
        self.k = lambda n: ingest.customer_key(self.hk, n)

    def tearDown(self):
        self.conn.close()

    def cid(self, digits):
        return self.conn.execute("SELECT customer_id FROM customer_phones WHERE customer_key = ?", (self.k(digits),)).fetchone()[0]

    def test_one_customer_per_new_number_and_repeatable(self):
        ingest.ingest_records(self.conn, [call("f1", "김민지", "010-1111-2222", "261001_090000"),
                                          call("f2", "김민지", "010-3333-4444", "261001_100000")])
        out = customers.rebuild(self.conn)
        self.assertEqual((out["customers"], out["phones"]), (2, 2))
        self.assertNotEqual(self.cid("01011112222"), self.cid("01033334444"))
        again = customers.rebuild(self.conn)
        self.assertEqual((again["created"], again["customers"]), (0, 2))

    def test_baekmega_two_numbers_become_one_customer(self):
        baekmega.ingest_records(self.conn, [{"접수번호": "o1", "진행상황": "접수완료", "휴대폰": "010-1111-2222",
                                             "연락처": "010-3333-4444", "담당자명": "김민지", "접수일자": datetime(2026, 10, 2)}])
        self.assertEqual(self.cid("01011112222"), self.cid("01033334444"))

    def test_hubspot_contact_keeps_customer_when_number_changes(self):
        a, b = self.k("01011112222"), self.k("01055556666")
        customers.link(self.conn, [a], "hubspot", contact_id="777")        # 예전 번호
        before = self.cid("01011112222")
        customers.link(self.conn, [b], "hubspot", contact_id="777")        # 같은 연락처, 번호가 바뀜
        self.assertEqual((self.cid("01055556666"), self.cid("01011112222")), (before, before))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 1)

    def test_link_merges_two_existing_customers(self):
        customers.ensure(self.conn, [self.k("01011112222"), self.k("01033334444")])
        n = customers.link(self.conn, [self.k("01011112222"), self.k("01033334444")], "manual")
        self.assertEqual((n, self.conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]), (1, 1))

    def test_order_counts_calls_on_the_old_number(self):
        self.conn.execute("INSERT INTO agents(name, sync_dir) VALUES ('김민지', '김민지')")
        ingest.ingest_records(self.conn, [call("f1", "김민지", "010-1111-2222", "261001_090000"),
                                          call("f2", "김민지", "010-1111-2222", "261002_090000")])  # 예전 번호로 2통
        customers.link(self.conn, [self.k("01011112222")], "hubspot", contact_id="777")
        baekmega.ingest_records(self.conn, [{"접수번호": "o1", "진행상황": "접수완료", "휴대폰": "010-5555-6666",
                                             "담당자명": "김민지", "접수일자": datetime(2026, 10, 3)}])  # 새 번호로 접수
        self.assertEqual(self.conn.execute("SELECT calls_before FROM order_funnel").fetchone()[0], 0)  # 아직 모름
        customers.link(self.conn, [self.k("01055556666")], "hubspot", contact_id="777")               # 같은 연락처로 확인
        attribution.recompute_orders(self.conn)
        self.assertEqual(self.conn.execute("SELECT calls_before FROM order_funnel").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
