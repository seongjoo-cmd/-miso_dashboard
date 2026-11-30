import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from cti import ingest
from cti.db import connect
from scripts import upload_health as U

TODAY = date(2026, 11, 30)   # 월요일. 어제 = 11/29(일)


def stamp(prefix, d, hh=9):
    return f"{prefix}-{d.replace('-', '')}{hh:02d}0000.xml"


def put(folder, name, ok=True):
    (folder / name).write_text('<smses count="1">\n<sms address="1" date="1" type="2" />\n' + ("</smses>\n" if ok else ""), encoding="utf-8")


class UploadHealthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conn = connect(":memory:")
        for n, hire, leave, active in (("정상", "2026-01-01", None, 1), ("지연", "2026-01-01", None, 1), ("중단", "2026-01-01", None, 1),
                                       ("구멍", "2026-01-01", None, 1), ("신입", "2026-11-26", None, 1), ("퇴사", "2026-01-01", "2026-11-20", 0), ("폴더없음", None, None, 1)):
            self.conn.execute("INSERT INTO agents(name, sync_dir, active, hire_date, leave_date) VALUES (?, ?, ?, ?, ?)",
                              (n, None if n == "폴더없음" else n, active, hire, leave))
            if n != "폴더없음":
                (self.root / n / f"{n}_콜로그").mkdir(parents=True)

    def tearDown(self):
        self.conn.close(); self.tmp.cleanup()

    def logdir(self, n):
        return self.root / n / f"{n}_콜로그"

    def fill(self, n, days, prefix="calls", ok=True):
        for d in days:
            put(self.logdir(n), stamp(prefix, d), ok)

    def result(self):
        data = U.build(self.conn, self.root, TODAY, datetime(2026, 11, 30, 8, 5))
        return data, {a["name"]: a for a in data["agents"]}

    def test_states_and_missing_dates(self):
        alld = U.window(TODAY)
        self.fill("정상", alld); self.fill("정상", alld, "sms")
        self.fill("지연", [d for d in alld if d <= "2026-11-27"])                              # 마지막 11/27 → 어제(11/29)보다 2일 늦음
        self.fill("중단", [d for d in alld if d <= "2026-11-22"])                              # 마지막 11/22 → 7일 늦음
        self.fill("구멍", [d for d in alld if d not in ("2026-11-24", "2026-11-25")])           # 중간 이틀이 빠짐
        self.fill("신입", ["2026-11-27", "2026-11-28", "2026-11-29"])                           # 첫 업로드 전은 빠진 날이 아님
        data, a = self.result()
        self.assertEqual(data["yesterday"], "2026-11-29")
        self.assertEqual((a["정상"]["calls"]["state"], a["정상"]["calls"]["missing"]), ("ok", []))
        self.assertEqual(a["지연"]["calls"]["state"], "late")
        self.assertEqual(a["지연"]["calls"]["missing"], ["2026-11-28", "2026-11-29"])
        self.assertEqual(a["중단"]["calls"]["state"], "stopped")
        self.assertEqual(a["구멍"]["calls"]["missing"], ["2026-11-24", "2026-11-25"])          # 중간에 빠진 날짜
        self.assertEqual(a["구멍"]["calls"]["state"], "ok")                                    # 그래도 마지막은 최신
        self.assertEqual(a["신입"]["calls"]["missing"], [])
        self.assertEqual(a["정상"]["sms"]["state"], "ok")
        self.assertEqual(a["정상"]["calls"]["by_date"]["2026-11-30"], 1)                      # 오늘 올라온 것도 센다
        self.assertNotIn("폴더없음", a)                                                         # 드라이브 폴더가 없으면 점검 대상이 아니다

    def test_history_gaps_and_rate(self):
        alld = U.window(TODAY)
        self.fill("구멍", [d for d in alld if d not in ("2026-11-24", "2026-11-25")])
        self.fill("중단", [d for d in alld if d <= "2026-11-22"])
        _, a = self.result()
        h = a["구멍"]["calls"]["history"]
        self.assertEqual(h["gaps"], [{"from": "2026-11-24", "to": "2026-11-25", "days": 2}])
        self.assertEqual((h["missing_days"], h["longest"], h["ongoing"]), (2, 2, False))
        self.assertEqual(h["rate"], round(h["ok_days"] * 100 / (h["ok_days"] + 2)))
        s = a["중단"]["calls"]["history"]
        self.assertTrue(s["ongoing"])                                    # 어제까지 이어서 끊김
        self.assertEqual((s["gaps"][-1]["to"], s["gaps"][-1]["days"]), ("2026-11-29", 7))

    def test_history_recordings_skip_weekends(self):
        h = U.history({"2026-11-20": 3, "2026-11-25": 2}, "2026-11-20", date(2026, 11, 29), None, weekdays_only=True)
        self.assertEqual(h["gaps"], [{"from": "2026-11-23", "to": "2026-11-24", "days": 2},
                                     {"from": "2026-11-26", "to": "2026-11-27", "days": 2}])
        self.assertTrue(h["ongoing"])                                    # 마지막 평일(11/27)까지 빠진 채라 아직 이어지는 중
        h2 = U.history({"2026-11-20": 1, "2026-11-27": 1}, "2026-11-20", date(2026, 11, 29), None, weekdays_only=True)
        self.assertFalse(h2["ongoing"])
        self.assertEqual(h2["gaps"], [{"from": "2026-11-23", "to": "2026-11-26", "days": 4}])

    def test_no_files_and_resigned_agent(self):
        self.fill("퇴사", [d for d in U.window(TODAY) if d <= "2026-11-20"])
        _, a = self.result()
        self.assertEqual(a["정상"]["calls"]["state"], "none")                                   # 파일이 하나도 없음
        self.assertEqual(a["퇴사"]["calls"]["missing"], [])                                      # 퇴사 후는 빠진 날이 아님
        self.assertFalse(a["퇴사"]["active"])

    def test_sms_incomplete_latest_file(self):
        alld = U.window(TODAY)
        self.fill("정상", [d for d in alld if d <= "2026-11-28"], "sms")
        put(self.logdir("정상"), stamp("sms", "2026-11-29", 22), ok=False)                    # 어제 올라왔지만 끝이 잘린 파일
        _, a = self.result()
        s = a["정상"]["sms"]
        self.assertTrue(s["incomplete_latest"])
        self.assertEqual((s["last"], s["newest"]), ("2026-11-28 09:00", "2026-11-29 22:00"))   # 완전한 마지막은 11/28
        self.assertEqual(s["state"], "late")

    def test_recordings_use_weekdays_only(self):
        for d, n in (("2026-11-23", 5), ("2026-11-24", 5), ("2026-11-26", 5), ("2026-11-27", 5)):   # 11/25(수) 평일에 0건
            for i in range(n):
                self.conn.execute("INSERT INTO calls(agent_id, customer_key, started_at, duration_sec, source_key) VALUES (?, 'k', ?, 60, ?)",
                                  (self.conn.execute("SELECT id FROM agents WHERE name='구멍'").fetchone()[0], f"{d} 10:0{i}:00", f"{d}{i}"))
        _, a = self.result()
        r = a["구멍"]["rec"]
        self.assertEqual(r["last"], "2026-11-27 10:04")
        self.assertIn("2026-11-25", r["missing"])
        self.assertNotIn("2026-11-28", r["missing"]); self.assertNotIn("2026-11-29", r["missing"])   # 토·일은 안 센다

    def test_sorted_problems_first_and_inactive_last(self):
        alld = U.window(TODAY)
        self.fill("정상", alld); self.fill("정상", alld, "sms"); self.fill("지연", [d for d in alld if d <= "2026-11-27"])
        aid = self.conn.execute("SELECT id FROM agents WHERE name='정상'").fetchone()[0]
        self.conn.execute("INSERT INTO calls(agent_id, customer_key, started_at, duration_sec, source_key) VALUES (?, 'k', '2026-11-29 10:00:00', 60, 'z')", (aid,))
        data, _ = self.result()
        names = [x["name"] for x in data["agents"]]
        self.assertEqual(names[-1], "퇴사")                                                    # 비활동은 맨 뒤
        self.assertLess(names.index("지연"), names.index("정상"))                               # 문제가 있는 사람이 위


if __name__ == "__main__":
    unittest.main()
