import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts import write_status as W


def make(d, k, name, rc, out="", sec=3):
    d = Path(d)
    (d / f"{k}.name").write_text(name, encoding="utf-8"); (d / f"{k}.rc").write_text(str(rc))
    (d / f"{k}.out").write_text(out, encoding="utf-8"); (d / f"{k}.sec").write_text(str(sec))


class WriteStatusTest(unittest.TestCase):
    def test_success_and_failure_shape(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, "01", "백메가 접수 적재", 0, "접수 14534건")
            make(t, "02", "드라이브 통화·문자·녹취 적재", 1,
                 "상담원 폴더 20개\nTraceback (most recent call last):\n  File \"x.py\", line 1\nOSError: [Errno 11] Resource deadlock avoided\n")
            d = W.build(Path(t), "2026-11-29", datetime(2026, 11, 30, 8, 3, 12))
        self.assertEqual((d["ran_at"], d["data_through"], d["ok"]), ("2026-11-30 08:03:12", "2026-11-29", False))
        self.assertEqual(d["failed"], [{"name": "드라이브 통화·문자·녹취 적재", "reason": "OSError: [Errno 11] Resource deadlock avoided"}])
        self.assertTrue(d["steps"][0]["ok"] and "reason" not in d["steps"][0])

    def test_last_ok_at_carries_over_only_when_failing(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, "01", "a", 1, "Error: x")
            bad = W.build(Path(t), "2026-11-29", datetime(2026, 12, 1, 8, 0), last_ok_at="2026-11-30 08:03:12")
            make(t, "01", "a", 0)
            good = W.build(Path(t), "2026-11-29", datetime(2026, 12, 2, 8, 0), last_ok_at="2026-11-30 08:03:12")
        self.assertEqual(bad["last_ok_at"], "2026-11-30 08:03:12")          # 실패한 날: 지난 성공 시각 유지
        self.assertEqual(good["last_ok_at"], "2026-12-02 08:00:00")         # 성공한 날: 오늘로 갱신

    def test_all_ok(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, "01", "a", 0); make(t, "02", "b", 0)
            d = W.build(Path(t), "2026-11-29")
        self.assertEqual((d["ok"], d["failed"]), (True, []))

    def test_reason_hides_phone_numbers_emails_and_paths(self):
        out = ("OSError: 읽지 못함 '/Users/miso/Library/CloudStorage/GoogleDrive-a@b.com/공유 드라이브/김철수/통화 녹음 010-1234-5678_261101_090000.m4a' "
               "(고객 01012345678, 연락처 +82 10 9876 5432)")
        r = W.reason_from_output(out, 1)
        for secret in ("1234-5678", "01012345678", "9876", "a@b.com", "/Users/miso", "GoogleDrive"):
            self.assertNotIn(secret, r)
        self.assertLessEqual(len(r), 160)

    def test_empty_output_still_has_a_reason_and_missing_files_count_as_failure(self):
        with tempfile.TemporaryDirectory() as t:
            make(t, "01", "무음", 7, "")
            (Path(t) / "02.name").write_text("파일 없음")              # rc 파일이 없으면 실패로 본다
            d = W.build(Path(t), "2026-11-29")
        self.assertEqual(d["failed"][0]["reason"], "종료 코드 7 (출력 없음)")
        self.assertEqual(d["failed"][1]["name"], "파일 없음")


if __name__ == "__main__":
    unittest.main()
