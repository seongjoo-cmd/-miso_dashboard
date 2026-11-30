import io
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from cti.db import connect
from scripts import load_drive_logs as L

T0 = datetime(2026, 10, 1, 9, 0, 0)


def ms(dt):
    return int(dt.timestamp() * 1000)


def calls_xml(entries):
    rows = "\n".join(f'  <call number="{n}" duration="{d}" date="{ms(t)}" type="2" presentation="1" contact_name="(Unknown)" />'
                     for n, d, t in entries)
    return f"<?xml version='1.0' ?>\n<calls count=\"{len(entries)}\" type=\"full\">\n{rows}\n</calls>\n"


class ParseTest(unittest.TestCase):
    def test_parse_calls(self):
        x = calls_xml([("010-1111-2222", 30, T0)])
        self.assertEqual(L.parse_calls(x), [["010-1111-2222", str(ms(T0)), "30", "2"]])

    def test_scan_messages_across_chunks_and_attachments(self):
        big = "A" * 50000  # 첨부 base64 흉내
        xml = ('<smses count="4">\n<sms protocol="0" address="+821011112222" date="111" type="2" body="안녕 &gt; 하세요" />\n'
               f'<mms date="222" msg_box="1" address="01033334444~01055556666"><parts><part data="{big}" /></parts></mms>\n'
               '<sms address="01077778888" date="333" type="3" body="초안" />\n'
               '<sms address="01099990000" date="444" type="1" body="x" />\n</smses>')
        for chunk in (64, 500, 10**6):
            got = list(L.scan_messages(io.StringIO(xml), chunk=chunk))
            self.assertEqual(got, [["+821011112222", "111", 2, "sms"], ["01033334444", "222", 1, "mms"],
                                   ["01099990000", "444", 1, "sms"]], chunk)


class ChainTest(unittest.TestCase):
    """매시간 최근 3통화만 담은 전체 백업. 첫 백업(3시 30분)의 창은 1~3번 통화라 0번은 어디에도 없다 → 복구 가능한 건 9건.
    모든 파일을 읽지 않아도 9건이 다 들어와야 한다."""

    def setUp(self):
        self.conn = connect(":memory:")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.calls = [(f"010-1111-{i:04d}", 10 + i, T0 + timedelta(hours=i)) for i in range(10)]
        for k in range(3, 10):  # 파일 k: k시간째 만든 백업, 그때까지의 최근 3통화
            made = T0 + timedelta(hours=k, minutes=30)
            window = [c for c in self.calls if c[2] <= made][-3:]
            (self.dir / f"calls-{made:%Y%m%d%H%M%S}.xml").write_text(calls_xml(window), encoding="utf-8")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM call_log").fetchone()[0]

    def test_chain_reads_overlapping_files_only(self):
        r = L.load_calls(self.conn, "김민지", self.dir)
        self.assertEqual(self.count(), 9)
        self.assertLess(r["files"], 7)  # 파일 7개를 다 읽지 않았다
        again = L.load_calls(self.conn, "김민지", self.dir)  # 다시 돌려도 그대로
        self.assertEqual((self.count(), again["added"]), (9, 0))
        self.assertLessEqual(again["files"], 1)

    def test_daily_run_reads_only_new_file(self):
        L.load_calls(self.conn, "김민지", self.dir)
        made = T0 + timedelta(hours=10, minutes=30)
        newc = self.calls + [("010-1111-0010", 5, T0 + timedelta(hours=10))]
        (self.dir / f"calls-{made:%Y%m%d%H%M%S}.xml").write_text(calls_xml(newc[-3:]), encoding="utf-8")
        r = L.load_calls(self.conn, "김민지", self.dir)
        self.assertEqual((self.count(), r["added"], r["files"]), (10, 1, 1))


class DeepAndDedupeTest(unittest.TestCase):
    def test_deep_reads_older_logs_even_when_db_has_newer(self):
        conn = connect(":memory:")
        h = lambda i: ("010-2222-%04d" % i, 10, T0 + timedelta(hours=i))
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            # 파일1(3시 백업): 0~2번 통화 · 파일2(5시 백업): 2~4번 통화
            (d / "calls-20261001120000.xml").write_text(calls_xml([h(0), h(1), h(2)]), encoding="utf-8")
            (d / "calls-20261001140000.xml").write_text(calls_xml([h(2), h(3), h(4)]), encoding="utf-8")
            conn.execute("INSERT INTO agents(name, sync_dir) VALUES ('김민지', '김민지')")
            conn.execute("INSERT INTO call_log(agent_id, customer_key, started_at, duration_sec, call_type) "
                         "VALUES (1, 'x', '2026-11-20 09:00:00', 5, 2)")   # DB 에는 이미 더 최신 기록이 있다
            first = L.load_calls(conn, "김민지", d)
            self.assertEqual((first["files"], first["added"]), (1, 3))      # 기본: 최신 파일만(겹침 기준으로 멈춤)
            deep = L.load_calls(conn, "김민지", d, deep=True)
            self.assertEqual((deep["files"], deep["added"]), (2, 2))        # deep: 오래된 파일까지 이어 읽어 0·1번 추가
        conn.close()

    def test_same_recording_in_two_drives_counts_once(self):
        conn = connect(":memory:")
        name = "통화 녹음 010-1111-2222_261001_090000.m4a"
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            for root, sub in ((Path(a), ""), (Path(b), "계약완료")):     # 한쪽은 계약완료 폴더 안
                (root / "김민지" / sub).mkdir(parents=True)
                (root / "김민지" / sub / name).write_bytes(b"x" * 100)
            conn.execute("INSERT INTO agents(name, sync_dir) VALUES ('김민지', '김민지')")
            L.load_recordings(conn, Path(a), "김민지", True)
            L.load_recordings(conn, Path(b), "김민지", False)
        n, c = conn.execute("SELECT COUNT(*), SUM(contracted) FROM calls").fetchone()
        self.assertEqual((n, c), (1, 1))   # 한 건, 계약완료 표시는 합쳐짐
        conn.close()


class SmsCompleteTest(unittest.TestCase):
    def test_truncated_latest_file_is_skipped(self):
        conn = connect(":memory:")
        conn.execute("INSERT INTO agents(name, sync_dir) VALUES ('김민지', '김민지')")
        ok = '<smses count="2" type="full">\n<sms address="01011112222" date="111" type="2" body="a" />\n</smses>\n'
        cut = '<smses count="9" type="full">\n<sms address="01033334444" date="222" type="2" body="b" />\n<sms address="0105'
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "sms-20261001120000.xml").write_text(ok, encoding="utf-8")
            (d / "sms-20261002120000.xml").write_text(cut, encoding="utf-8")   # 더 최신이지만 끊김
            self.assertFalse(L.is_complete(d / "sms-20261002120000.xml"))
            r = L.load_sms(conn, "김민지", d)
        self.assertEqual((r["read"], r["added"], r["incomplete"]), (True, 1, True))
        self.assertEqual(conn.execute("SELECT sent_at FROM messages").fetchall().__len__(), 1)
        conn.close()


class RecordingsTest(unittest.TestCase):
    def test_lists_without_opening_and_flags_contract_folder(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "김민지" / "계약완료").mkdir(parents=True)
            (root / "김민지" / "김민지_콜로그").mkdir()
            (root / "김민지" / "통화 녹음 010-1111-2222_261001_090000.m4a").write_bytes(b"x" * 10)
            (root / "김민지" / "계약완료" / "통화 녹음 010-3333-4444_261002_100000.m4a").write_bytes(b"x" * 20)
            (root / "김민지" / "김민지_콜로그" / "calls-20261001000000.xml").write_text("<calls/>")
            got = {n: (s, c) for _, n, s, c in L.recordings(root, "김민지", "김민지_콜로그")}
            self.assertEqual(got, {"통화 녹음 010-1111-2222_261001_090000.m4a": (10, False),
                                   "통화 녹음 010-3333-4444_261002_100000.m4a": (20, True)})


if __name__ == "__main__":
    unittest.main()
