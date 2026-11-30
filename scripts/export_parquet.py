"""공유용 DB(scripts.export_shared_db 결과)를 Parquet 파일로 바꿔 정적 웹 도구(site/)에서 쓸 수 있게 한다.

    pip install duckdb
    python -m scripts.export_parquet [--src data/share/miso_analytics.db] [--out site/data]

표마다 <표>.parquet 하나와, 표·열·건수를 적은 manifest.json 을 만든다. customer_key 가 있는 표에는 customer_id 열을 붙인다
(번호가 바뀐 고객도 한 사람으로 묶어 볼 수 있다). 시각은 'YYYY-MM-DD HH:MM:SS' 글자 그대로 둔다(SQL 에서 ::TIMESTAMP 로 바꿔 쓴다).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

SKIP = {"customer_phones", "settings"}
# 표마다 기간을 보여 줄 시각 열
TIME_COL = {"calls": "started_at", "call_log": "started_at", "messages": "sent_at", "after_work": "started_at", "install_status": "ordered_at",
            "order_funnel": "ordered_at", "install_status_history": "seen_at", "hubspot_deals": "contracted_at", "breaks": "started_at"}          # customer_phones 는 customer_id 를 붙이는 데만 쓴다


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=str(root / "data" / "share" / "miso_analytics.db"))
    ap.add_argument("--out", default=str(root / "site" / "data"))
    a = ap.parse_args()
    try:
        import duckdb
    except ImportError:
        print("duckdb 가 필요해요: pip install duckdb")
        return 2
    src, out = Path(a.src), Path(a.out)
    if not src.exists():
        print(f"공유용 DB 가 없어요: {src}\n먼저 python -m scripts.export_shared_db 를 실행하세요.")
        return 1
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.parquet"):
        f.unlink()
    sq = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    tables = [r[0] for r in sq.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    has_cp = "customer_phones" in tables
    db = duckdb.connect()
    db.execute("INSTALL sqlite; LOAD sqlite;")
    db.execute(f"ATTACH '{src}' AS s (TYPE sqlite, READ_ONLY)")
    manifest = {"built_at": datetime.now().isoformat(sep=" ", timespec="seconds"), "tables": {}}
    for t in tables:
        if t in SKIP:
            continue
        cols = [r[1] for r in sq.execute(f"PRAGMA table_info({t})")]
        n = sq.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        if "customer_key" in cols and has_cp and t != "customers":
            sel = f"SELECT x.*, p.customer_id FROM s.{t} x LEFT JOIN s.customer_phones p ON p.customer_key = x.customer_key"
            cols = cols + ["customer_id"]
        else:
            sel = f"SELECT * FROM s.{t}"
        dest = out / f"{t}.parquet"
        db.execute(f"COPY ({sel}) TO '{dest}' (FORMAT parquet, COMPRESSION zstd)")
        types = {r[0]: r[1] for r in db.execute(f"DESCRIBE SELECT * FROM '{dest}'").fetchall()}
        manifest["tables"][t] = {"rows": n, "mb": round(dest.stat().st_size / 1e6, 2),
                                 "columns": [{"name": c, "type": types.get(c, "")} for c in cols]}
        if t in TIME_COL and n:
            lo, hi = db.execute(f"SELECT min({TIME_COL[t]}), max({TIME_COL[t]}) FROM '{dest}'").fetchone()
            manifest["tables"][t]["period"] = [str(lo)[:10], str(hi)[:10]]
        print(f"  {t:<24}{n:>10,}행  {manifest['tables'][t]['mb']:>6}MB")
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(v["mb"] for v in manifest["tables"].values())
    big = [t for t, v in manifest["tables"].items() if v["mb"] > 24]
    print(f"합계 {total:.1f}MB → {out}")
    if big:
        print(f"[주의] Cloudflare Pages 는 파일 하나가 25MB 를 넘으면 안 돼요: {', '.join(big)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
