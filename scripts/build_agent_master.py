"""상담원 마스터(agents)를 백메가 담당자 + 드라이브 에이전트 폴더로 만든다. 다시 돌려도 안전하다(이름 기준 갱신).

    python -m scripts.build_agent_master [--sync-root <드라이브 폴더>] [--dry-run]

규칙
- 상담원 = 백메가 담당자명 ∪ 드라이브 폴더 이름(이름은 NFC 로 맞춰 같은 사람으로 본다).
- 활동 중(active=1): 최근 ACTIVE_DAYS 일 안에 백메가 접수가 있거나, 백메가엔 없고 드라이브 폴더만 있는 사람(새 상담원).
  그 밖(예전 담당자)은 active=0 으로 만들어 지난 실적이 이름에 연결되게 한다.
- 상담원이 아닌 것: 폴더 '퇴사자'·'관리자'·'INT_녹취_과거'·'…_테스트', 백메가 '미소_마스터'.
- name 은 NFC, sync_dir 은 디스크에 있는 이름 그대로(기존 적재 코드가 그대로 비교한다).
DB 는 DATABASE_URL → CTI_DB → data/cti.db 순서.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti.baekmega import nfc  # noqa: E402
from cti.db import connect  # noqa: E402

ACTIVE_DAYS = 30
NOT_AGENT_FOLDERS = {"퇴사자", "관리자", "INT_녹취_과거"}
NOT_AGENT_NAMES = {"미소_마스터"}
DEFAULT_ROOT = os.environ.get("CTI_DRIVE_ROOT", "")   # 동기화된 드라이브 폴더. data/pipeline.env 에 적어 둔다(저장소에 안 올라감)


def is_agent_name(name: str) -> bool:
    return name not in NOT_AGENT_FOLDERS and name not in NOT_AGENT_NAMES and not name.endswith("_테스트")


def plan(conn, folders: dict[str, str], today: datetime | None = None) -> list[dict]:
    """folders: NFC 이름 → 디스크 폴더 이름. 반환: [{name, sync_dir, active, why}]"""
    since = ((today or datetime.now()) - timedelta(days=ACTIVE_DAYS)).strftime("%Y-%m-%d")
    last = {nfc(r[0]): r[1] for r in conn.execute(
        "SELECT agent_name, MAX(ordered_at) FROM install_status WHERE agent_name IS NOT NULL GROUP BY 1").fetchall()}
    left = {nfc(r[0]) for r in conn.execute("SELECT name FROM agents WHERE employment_status = '퇴사' "
                                            "OR (leave_date IS NOT NULL AND leave_date <> '')").fetchall()}
    out = []
    for name in sorted((set(last) | set(folders)) ):
        if not is_agent_name(name):
            continue
        recent = bool(last.get(name) and last[name][:10] >= since)
        if name in left:
            active, why = 0, "퇴사일이 입력됨"
        elif recent:
            active, why = 1, "최근 접수 있음"
        elif name in folders and name not in last:
            active, why = 1, "드라이브 폴더만 있음(새 상담원 추정)"
        else:
            active, why = 0, "최근 접수 없음(예전 담당자)"
        out.append({"name": name, "sync_dir": folders.get(name), "active": active, "why": why})
    return out


def apply(conn, rows: list[dict]) -> dict:
    existing = {nfc(r["name"]): r["id"] for r in conn.execute("SELECT id, name FROM agents").fetchall()}
    added = updated = 0
    for r in rows:
        if r["name"] in existing:
            conn.execute("UPDATE agents SET sync_dir = COALESCE(?, sync_dir), active = ? WHERE id = ?",
                         (r["sync_dir"], r["active"], existing[r["name"]]))
            updated += 1
        else:
            conn.execute("INSERT INTO agents(name, sync_dir, active) VALUES (?, ?, ?)",
                         (r["name"], r["sync_dir"], r["active"]))
            added += 1
    # 이미 적재한 백메가 주문을 상담원에 연결
    ids = {nfc(r["name"]): r["id"] for r in conn.execute("SELECT id, name FROM agents").fetchall()}
    linked = 0
    for (n,) in conn.execute("SELECT DISTINCT agent_name FROM install_status WHERE agent_name IS NOT NULL").fetchall():
        if nfc(n) in ids:
            conn.execute("UPDATE install_status SET agent_id = ? WHERE agent_name = ?", (ids[nfc(n)], n))
            linked += 1
    conn.commit()
    return {"added": added, "updated": updated, "linked_names": linked}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sync-root", default=DEFAULT_ROOT)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not a.sync_root:
        print("드라이브 폴더 경로가 없어요. --sync-root 로 주거나 환경 변수 CTI_DRIVE_ROOT 를 정하세요.")
        return 2
    root = Path(a.sync_root)
    folders = {nfc(p.name): p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")} if root.is_dir() else {}
    if not folders:
        print(f"[경고] 드라이브 폴더를 못 읽었어요: {root}")
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(
        Path(__file__).resolve().parent.parent / "data" / "cti.db")
    conn = connect(target)
    try:
        rows = plan(conn, folders)
        for r in rows:
            print(f"{'●' if r['active'] else '○'} {r['name']:<8} {'폴더있음' if r['sync_dir'] else '폴더없음'}  {r['why']}")
        print(f"→ 활동 {sum(r['active'] for r in rows)}명 · 비활동 {sum(1 - r['active'] for r in rows)}명")
        if not a.dry_run:
            print(apply(conn, rows))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
