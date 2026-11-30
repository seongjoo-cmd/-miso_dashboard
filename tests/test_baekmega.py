import unittest
from datetime import datetime

from cti import baekmega, ingest
from cti.db import connect


def rec(ref, status="접수완료", phone="010-1111-2222", agent="김민지", **kw):
    base = {"접수번호": ref, "진행상황": status, "휴대폰": phone, "연락처": "", "담당자명": agent,
            "접수일자": datetime(2026, 10, 1, 9, 30), "통신사": "KT (일반)", "상품종류": "인터넷", "상품명": "인터넷+TV",
            "개통일자": None, "환수일자": None, "정산일자": None, "송금일자": None, "정산진행상황": "정산이전",
            "등록일자": datetime(2026, 10, 1, 9, 0)}
    base.update(kw)
    return base


class BaekmegaTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect(":memory:")
        self.conn.execute("INSERT INTO agents(name) VALUES ('김민지')")
        self.hk = ingest.hash_key(self.conn)

    def tearDown(self):
        self.conn.close()

    def row(self, ref):
        return self.conn.execute("SELECT * FROM install_status WHERE order_ref = ?", (ref,)).fetchone()

    def test_status_mapping(self):
        n = baekmega.normalize_status
        self.assertEqual(n("접수취소", None, None), "취소")
        self.assertEqual(n("송금완료", "2026-10-05 00:00:00", None), "설치완료")
        self.assertEqual(n("송금완료", "2026-10-05 00:00:00", "2026-11-01 00:00:00"), "취소")  # 환수
        self.assertEqual(n("개통중", None, None), "진행중")
        self.assertEqual(n("접수완료", None, None), "접수")

    def test_load_and_keys(self):
        out = baekmega.ingest_records(self.conn, [
            rec("o1", "송금완료", 개통일자=datetime(2026, 10, 5), 송금일자=datetime(2026, 10, 20)),
            rec("o2", "접수취소", phone="", 연락처="01099998888", agent="퇴사자A"),
        ])
        self.assertEqual((out["rows"], out["new"], out["agents_not_found"]), (2, 2, ["퇴사자A"]))
        a = self.row("o1")
        self.assertEqual((a["status"], a["opened_at"], a["ordered_at"], a["paid_at"]),
                         ("설치완료", "2026-10-05 00:00:00", "2026-10-01 09:30:00", "2026-10-20 00:00:00"))
        self.assertEqual(a["customer_key"], ingest.customer_key(self.hk, "01011112222"))
        self.assertEqual(a["agent_id"], 1)
        b = self.row("o2")  # 휴대폰이 없으면 연락처를 키로
        self.assertEqual(b["customer_key"], ingest.customer_key(self.hk, "01099998888"))
        self.assertIsNone(b["agent_id"])

    def test_no_personal_columns_are_read(self):
        r = rec("o1")
        r.update({"주민/사업자": "900101-1234567", "계좌/카드번호": "123-456", "설치주소1": "서울"})
        baekmega.ingest_records(self.conn, [r])
        dump = " ".join(str(v) for v in tuple(self.row("o1")))
        for secret in ("900101", "123-456", "서울"):
            self.assertNotIn(secret, dump)

    def test_reload_keeps_first_seen_and_logs_changes(self):
        baekmega.ingest_records(self.conn, [rec("o1", "접수완료")], now="2026-11-01 00:00:00")
        baekmega.ingest_records(self.conn, [rec("o1", "접수완료")], now="2026-11-02 00:00:00")  # 변화 없음
        baekmega.ingest_records(self.conn, [rec("o1", "송금완료", 개통일자=datetime(2026, 11, 3))],
                                now="2026-11-04 00:00:00")
        r = self.row("o1")
        self.assertEqual((r["first_seen"], r["last_seen"], r["status"]),
                         ("2026-11-01 00:00:00", "2026-11-04 00:00:00", "설치완료"))
        hist = self.conn.execute("SELECT status, seen_at FROM install_status_history ORDER BY id").fetchall()
        self.assertEqual([(h["status"], h["seen_at"]) for h in hist],
                         [("접수", "2026-11-01 00:00:00"), ("설치완료", "2026-11-04 00:00:00")])

    def test_old_orders_survive_when_sheet_drops_them(self):
        baekmega.ingest_records(self.conn, [rec("old"), rec("o1")])
        baekmega.ingest_records(self.conn, [rec("o1")])  # 시트에서 old 가 사라져도 DB 에는 남는다
        self.assertIsNotNone(self.row("old"))

    def test_agent_match_ignores_unicode_form(self):
        import unicodedata
        nfd = unicodedata.normalize("NFD", "김민지")  # 맥 폴더 이름처럼 분해된 한글
        self.conn.execute("DELETE FROM agents")
        self.conn.execute("INSERT INTO agents(name, sync_dir) VALUES (?, ?)", (nfd, nfd))
        out = baekmega.ingest_records(self.conn, [rec("o1", agent="김민지")])
        self.assertEqual(out["agents_not_found"], [])
        self.assertEqual(self.row("o1")["agent_id"], 1)

    def test_installed_at_flows_into_attribution(self):
        key = ingest.customer_key(self.hk, "01011112222")
        self.conn.execute("INSERT INTO hubspot_deals(deal_id, customer_key, contracted_at) VALUES ('d1', ?, '2026-10-03 12:00:00')", (key,))
        baekmega.ingest_records(self.conn, [rec("o1", "송금완료", 개통일자=datetime(2026, 10, 5))])
        r = self.conn.execute("SELECT installed_at FROM deal_attribution WHERE deal_id = 'd1'").fetchone()
        self.assertEqual(r["installed_at"], "2026-10-05 00:00:00")


if __name__ == "__main__":
    unittest.main()
