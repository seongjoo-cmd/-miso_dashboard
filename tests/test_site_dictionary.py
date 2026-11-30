import json
import unittest
from pathlib import Path

from cti.db import connect

ROOT = Path(__file__).resolve().parent.parent
SHARED_SKIP = {"settings", "customer_phones", "users", "sessions", "signup_codes", "drive_tasks", "backups", "call_log_files"}


class SiteDictionaryTest(unittest.TestCase):
    """웹 도구의 표·열 설명서(dictionary.json)에 빠진 표나 열이 없어야 한다."""

    def test_every_table_and_column_is_documented(self):
        d = json.load(open(ROOT / "site" / "dictionary.json", encoding="utf-8"))["tables"]
        c = connect(":memory:")
        missing = []
        for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            if t in SHARED_SKIP:
                continue
            cols = [r[1] for r in c.execute(f"PRAGMA table_info({t})")]
            if "customer_key" in cols and t != "customers":
                cols.append("customer_id")           # 공유본에서 붙는 열
            doc = d.get(t)
            if not doc:
                missing.append(t)
                continue
            for k in ("title", "desc", "source", "use", "columns"):
                if not doc.get(k):
                    missing.append(f"{t}.{k}")
            missing += [f"{t}.{col}" for col in cols if col not in doc.get("columns", {})]
        c.close()
        self.assertEqual(missing, [])

    def test_presets_have_folder_title_and_description(self):
        for p in json.load(open(ROOT / "site" / "presets.json", encoding="utf-8")):
            with self.subTest(preset=p["id"]):
                self.assertTrue(p.get("name") and p.get("folder") and p.get("desc") and p.get("sql"))


if __name__ == "__main__":
    unittest.main()
