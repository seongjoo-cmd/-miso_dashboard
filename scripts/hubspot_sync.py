"""허브스팟 계약 완료 딜을 증분으로 가져온다(마지막 동기화 이후 바뀐 딜만). 일일 파이프라인의 한 단계.

    python -m scripts.hubspot_sync [--max-sec 1500] [--scope won|all|both]

won: 계약 완료 딜(계약 고객 표·귀속에 쓰임). all: 2월 이후 생성된 모든 딜(계약 안 된 딜·사유·단계 포함). both: 둘 다(기본).

토큰은 HUBSPOT_TOKEN(data/pipeline.env). 없으면 건너뛴다(성공 처리하지 않고 메시지만 남김). 오류가 나면 종료 코드 1.
시간이 다 되면 위치를 저장하고 멈춘다 — 다음 회차가 이어서 받는다.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti import attribution, hubspot  # noqa: E402
from cti.db import connect  # noqa: E402


def run(conn, max_sec: float = 1500.0, budget: float = 120.0, scope: str = "won") -> dict:
    """sync 를 끝날 때까지 반복한다. 반환: {done, deals, error}"""
    t0, deals = time.time(), 0
    while True:
        r = hubspot.sync(conn, budget=budget, scope=scope)
        deals += r.get("deals", 0)
        if r.get("error") or r.get("busy"):
            return {"done": False, "deals": deals, "error": r.get("error") or "다른 동기화가 실행 중이에요"}
        if r.get("done"):
            attribution.recompute_orders(conn)  # 딜이 바뀌었을 수 있으니 접수별 퍼널도 갱신
            return {"done": True, "deals": deals, "error": None}
        if time.time() - t0 > max_sec:
            return {"done": False, "deals": deals, "error": None}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-sec", type=float, default=1500.0, help="범위마다 최대 시간(초)")
    ap.add_argument("--scope", choices=("won", "all", "both"), default="both")
    a = ap.parse_args()
    if not hubspot.token():
        print("HUBSPOT_TOKEN 이 없어 허브스팟 동기화를 건너뛰어요.")
        return 0
    conn = connect(os.environ.get("CTI_DB") or str(Path(__file__).resolve().parent.parent / "data" / "real.db"))
    bad = 0
    for scope in (("won", "all") if a.scope == "both" else (a.scope,)):
        r = run(conn, a.max_sec, scope=scope)
        n = conn.execute("SELECT COUNT(DISTINCT deal_id) FROM hubspot_deals").fetchone()[0]
        label = "계약 딜" if scope == "won" else "전체 딜"
        if r["error"]:
            print(f"허브스팟 {label} 동기화 실패: {r['error']} (이번 회차 {r['deals']}건, DB 딜 {n}건)")
            bad = 1
        else:
            print(f"허브스팟 {label} 동기화 {'완료' if r['done'] else '시간 제한으로 중간 저장(다음 회차에 이어서)'}: 이번 회차 {r['deals']}건, DB 딜 {n}건")
    return bad


if __name__ == "__main__":
    sys.exit(main())
