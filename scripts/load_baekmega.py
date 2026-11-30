"""백메가 접수 리스트(엑셀 .xlsx 또는 .csv)를 DB 의 install_status 에 누적한다.

    python -m scripts.load_baekmega ~/Desktop/speed_raw/downloads/raw_xxx.xlsx

DB 는 환경 변수 DATABASE_URL(Postgres) → CTI_DB → data/cti.db 순서로 고른다.
.xlsx 를 읽으려면 openpyxl 이 필요하다(speed_raw/.venv 에 있음). 필요한 열만 읽는다.
"""
import csv
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti import baekmega  # noqa: E402
from cti.db import connect  # noqa: E402


def read_records(path: str):
    if path.lower().endswith(".csv"):
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                yield {k: row.get(k) for k in baekmega.PICK}
        return
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).active
    rows = ws.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows)]
    idx = {name: header.index(name) for name in baekmega.PICK if name in header}
    missing = [n for n in baekmega.PICK if n not in idx]
    if missing:
        sys.exit(f"[중단] 엑셀에 없는 열: {', '.join(missing)}")
    for r in rows:
        yield {name: r[i] for name, i in idx.items()}


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(
        Path(__file__).resolve().parent.parent / "data" / "cti.db")
    conn = connect(target)
    try:
        out = baekmega.ingest_records(conn, read_records(argv[1]))
    finally:
        conn.close()
    print(f"접수 {out['rows']}건 · 새로 {out['new']}건 · 상태 바뀜 {out['changed']}건")
    if out["agents_not_found"]:
        print(f"상담원 이름이 없어 연결하지 못한 담당자 {len(out['agents_not_found'])}명: "
              + ", ".join(out["agents_not_found"][:20]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
