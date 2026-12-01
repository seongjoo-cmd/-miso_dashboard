"""팀이 함께 분석할 수 있는 공유용 DB(SQLite 파일)를 만든다. 개인정보와 비밀값은 빼고, 빠졌는지 검사한다.

    python -m scripts.export_shared_db [--src data/real.db] [--out data/share/miso_analytics.db]

뺀 것
- 고객 전체 전화번호(calls·call_log·messages 의 customer_phone) → 비움. 가린 번호(010-****-1234)와 해시(customer_key)는 남김.
- 녹취 파일 이름이 들어 있는 calls.drive_file_id (이름에 번호가 있음) → 비움.
- 해시 비밀키(settings.customer_hash_key)와 로그인·세션·인증번호·백업 표 → 삭제.
- HubSpot 표(hubspot_deals·hubspot_contracts·deal_attribution)는 비어 있으면 뺀다(연결 후 채워지면 다시 들어옴). 비밀키가 없으면 해시에서 번호를 되돌릴 수 없다.
검사: 남은 모든 글자 열에서 전화번호 모양을 찾고, 하나라도 나오면 파일을 지우고 실패한다.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

DROP_TABLES = ["users", "sessions", "signup_codes", "drive_tasks", "backups", "call_log_files"]
KEEP_SETTINGS = ("min_call_sec", "fallback_kbps", "after_work_window_min")
# HubSpot 을 연결하기 전에는 비어 있어서 공유본에서 뺀다. 데이터가 채워지면 자동으로 다시 들어온다.
DROP_IF_EMPTY = ["hubspot_deals", "hubspot_contracts", "deal_attribution"]
BLANK_COLUMNS = [("calls", "customer_phone"), ("call_log", "customer_phone"), ("messages", "customer_phone"),
                 ("calls", "drive_file_id")]
HASH_COLUMNS = {"customer_key", "alt_customer_key", "source_key"}   # 해시(16진수)라 번호 모양 검사에서 뺀다
# 허브스팟이 붙인 숫자 번호(딜·연락처 ID)는 11~12자리라 번호 모양과 우연히 겹친다. 전화번호가 아니라서 검사에서 뺀다.
ID_COLUMNS = {("customers", "hubspot_contact_id"), ("deal_attribution", "deal_id"), ("hubspot_contracts", "deal_id"),
              ("hubspot_deals", "deal_id"), ("order_funnel", "deal_id")}
# 전화번호 모양: 01x-xxx(x)-xxxx / 01xxxxxxxxx / +82
PATTERNS = ["*01[016789]-[0-9][0-9][0-9]*-[0-9][0-9][0-9][0-9]*",
            "*01[016789][0-9][0-9][0-9][0-9][0-9][0-9][0-9]*",
            "*+82*"]


class LeakError(RuntimeError):
    pass


def scrub(db: sqlite3.Connection) -> None:
    existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for t, c in BLANK_COLUMNS:
        if t in existing and c in {r[1] for r in db.execute(f"PRAGMA table_info({t})")}:
            db.execute(f"UPDATE {t} SET {c} = NULL")
    for t in DROP_TABLES:
        db.execute(f"DROP TABLE IF EXISTS {t}")
    for t in DROP_IF_EMPTY:
        if t in existing and db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0:
            db.execute(f"DROP TABLE {t}")
    if "settings" in existing:
        db.execute(f"DELETE FROM settings WHERE key NOT IN ({','.join('?' * len(KEEP_SETTINGS))})", KEEP_SETTINGS)
    db.commit()


def find_leaks(db: sqlite3.Connection) -> list[str]:
    """남아 있으면 안 되는 것을 찾는다: 비워야 할 열이 안 비었거나, 글자 열에 번호 모양이 있음."""
    leaks = []
    existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for t, c in BLANK_COLUMNS:
        if t in existing and c in {r[1] for r in db.execute(f"PRAGMA table_info({t})")}:
            n = db.execute(f"SELECT COUNT(*) FROM {t} WHERE {c} IS NOT NULL").fetchone()[0]
            if n:
                leaks.append(f"{t}.{c}: 비워야 하는데 {n}건 남음")
    if "settings" in existing and db.execute("SELECT COUNT(*) FROM settings WHERE key = 'customer_hash_key'").fetchone()[0]:
        leaks.append("settings.customer_hash_key: 비밀키가 남음")
    for t in sorted(existing):
        for _, col, typ, *_ in db.execute(f"PRAGMA table_info({t})").fetchall():
            if col in HASH_COLUMNS or (t, col) in ID_COLUMNS or not (typ or "").upper().startswith(("TEXT", "VARCHAR", "")):
                continue
            where = " OR ".join(f"{col} GLOB ?" for _ in PATTERNS)
            n = db.execute(f"SELECT COUNT(*) FROM {t} WHERE {col} IS NOT NULL AND ({where})", PATTERNS).fetchone()[0]
            if n:
                leaks.append(f"{t}.{col}: 전화번호 모양 {n}건")
    return leaks


def export(src: str, out: str) -> dict:
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(out)
    try:
        s.backup(d)          # 적재가 도는 중이어도 일관된 복사본
        scrub(d)
        leaks = find_leaks(d)
        if leaks:
            raise LeakError("; ".join(leaks))
        d.execute("VACUUM")
        counts = {t: d.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for (t,) in d.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")}
    except Exception:
        d.close()
        out_path.unlink(missing_ok=True)
        raise
    finally:
        s.close()
        try:
            d.close()
        except sqlite3.ProgrammingError:
            pass
    return {"out": str(out_path), "mb": round(out_path.stat().st_size / 1e6, 1), "tables": counts}


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=os.environ.get("CTI_DB") or str(root / "data" / "real.db"))
    ap.add_argument("--out", default=str(root / "data" / "share" / "miso_analytics.db"))
    a = ap.parse_args()
    try:
        r = export(a.src, a.out)
    except LeakError as e:
        print(f"[중단] 개인정보가 남아 있어 파일을 만들지 않았어요: {e}")
        return 1
    print(f"공유용 DB 생성: {r['out']} ({r['mb']}MB) — 개인정보 검사 통과")
    for t, n in r["tables"].items():
        print(f"  {t:<26}{n:>10,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
