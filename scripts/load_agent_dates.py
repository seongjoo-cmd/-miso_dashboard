"""상담원 입사일·퇴사일을 agents 에 넣는다. 근속 기간별 성과 비교용.

    python -m scripts.load_agent_dates --template data/상담원_입퇴사일_양식.csv   # 이름 목록이 채워진 양식 만들기
    python -m scripts.load_agent_dates data/상담원_입퇴사일.csv                    # 채운 파일 읽어 넣기

CSV(UTF-8, 엑셀에서 'CSV UTF-8' 로 저장) 열: 이름, 입사일, 퇴사일. 퇴사일이 비어 있으면 재직 중이에요.
날짜는 2026-03-05, 2026.3.5, 2026/03/05, '2026. 3. 5.' 모두 읽어요. 이름은 백메가 담당자명(상담원 이름)과 같아야 해요.
퇴사일이 있는 상담원은 활동 여부(active)가 0 이 돼요. DB 는 DATABASE_URL → CTI_DB → data/cti.db.
"""
from __future__ import annotations

import csv
import os
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti.baekmega import nfc  # noqa: E402
from cti.db import connect  # noqa: E402

NAME_KEYS = ("이름", "상담원", "name")
HIRE_KEYS = ("입사일", "hire_date")
LEAVE_KEYS = ("퇴사일", "leave_date")


def parse_date(text) -> str | None:
    """여러 모양의 날짜 글자 → 'YYYY-MM-DD'. 비었으면 None, 이상하면 ValueError."""
    t = ("" if text is None else str(text)).strip()
    if not t:
        return None
    m = re.fullmatch(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*", t) or re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t)
    if not m:
        raise ValueError(f"날짜를 읽을 수 없어요: {t!r}")
    y, mo, d = map(int, m.groups())
    return date(y, mo, d).isoformat()      # 2월 30일 같은 값이면 ValueError


def _pick(row: dict, keys) -> str:
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return ""


def load(conn, rows) -> dict:
    ids = {nfc(r["name"]): r["id"] for r in conn.execute("SELECT id, name FROM agents").fetchall()}
    out = {"updated": 0, "not_found": [], "errors": []}
    for i, row in enumerate(rows, start=2):
        name = nfc(str(_pick(row, NAME_KEYS)).strip())
        if not name:
            continue
        try:
            hire, leave = parse_date(_pick(row, HIRE_KEYS)), parse_date(_pick(row, LEAVE_KEYS))
            if hire and leave and leave < hire:
                raise ValueError(f"퇴사일({leave})이 입사일({hire})보다 빨라요")
        except ValueError as e:
            out["errors"].append(f"{i}행 {name}: {e}")
            continue
        if name not in ids:
            out["not_found"].append(name)
            continue
        conn.execute("UPDATE agents SET hire_date = ?, leave_date = ? WHERE id = ?", (hire, leave, ids[name]))
        if leave:
            conn.execute("UPDATE agents SET active = 0 WHERE id = ?", (ids[name],))
        out["updated"] += 1
    conn.commit()
    return out


def write_template(conn, path: str) -> int:
    rows = conn.execute("""
        SELECT a.name, a.hire_date, a.leave_date, a.active,
               (SELECT MIN(ordered_at) FROM install_status i WHERE i.agent_id = a.id),
               (SELECT MAX(ordered_at) FROM install_status i WHERE i.agent_id = a.id),
               (SELECT MIN(started_at) FROM calls c WHERE c.agent_id = a.id)
        FROM agents a ORDER BY a.active DESC, a.name""").fetchall()
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["이름", "입사일", "퇴사일", "참고: 활동 여부", "참고: 첫 접수일", "참고: 마지막 접수일", "참고: 첫 통화일(녹취)"])
        for r in rows:
            w.writerow([r[0], r[1] or "", r[2] or "", "활동" if r[3] else "비활동", (r[4] or "")[:10], (r[5] or "")[:10], (r[6] or "")[:10]])
    return len(rows)


def main(argv: list[str]) -> int:
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(
        Path(__file__).resolve().parent.parent / "data" / "cti.db")
    if len(argv) == 3 and argv[1] == "--template":
        conn = connect(target)
        print(f"양식을 만들었어요: {argv[2]} ({write_template(conn, argv[2])}명)")
        return 0
    if len(argv) != 2:
        print(__doc__)
        return 2
    with open(argv[1], encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    conn = connect(target)
    r = load(conn, rows)
    print(f"반영 {r['updated']}명")
    if r["not_found"]:
        print(f"상담원 목록에 없는 이름 {len(r['not_found'])}명: {', '.join(r['not_found'])}")
    for e in r["errors"]:
        print("[오류]", e)
    return 1 if r["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
