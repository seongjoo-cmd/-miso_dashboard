"""인사 명단(퇴사자·재직자)을 agents 와 agent_stints 에 넣는다. 근속 기간·팀별 성과 비교용.

    python -m scripts.load_agent_roster --leavers data/hr/leavers.txt --current data/hr/current.txt

명단 모양(탭이나 공백으로 나뉜 줄, 첫 줄은 제목):
  퇴사자  이름  직책  팀  입사일  퇴사일(비어도 됨)          예) 홍길동  Agent  Cross  25.03.17  25.09.07
  재직자  이름  팀  직책  (팀 팀 반복)  입사일                예) 김철수  Self  Agent  Self  Self  25.03.31
날짜는 YY.MM.DD. 퇴사일 칸이 날짜가 아니면(예: '??') 모르는 것으로 본다.

규칙
- 퇴사자인데 퇴사일이 비어 있으면: 같은 이름이 나중에 재입사했으면 '재입사 전날', 아니면 그 상담원의 마지막 녹취일을 퇴사일로 추정한다.
  녹취가 없거나 입사일보다 앞서면 마지막 백메가 접수일(2026-11-30 결정)을 쓴다. 그것도 없으면 '미상'(활동 여부는 0).
- 한 사람이 여러 번 입사했으면 agent_stints 에 모두 넣고, agents 에는 가장 최근 입사 기록을 넣는다.
- 활동 여부(active): 퇴사 = 0 · 재직 Agent = 1 · 재직한 관리자·SV 등은 최근 30일 안에 접수가 있으면 1.
- 상담원 목록(agents)에 없는 이름은 만들지 않는다(우리 데이터에 통화·접수가 없는 사람).
DB 는 DATABASE_URL → CTI_DB → data/cti.db.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti.baekmega import nfc  # noqa: E402
from cti.db import connect  # noqa: E402

ROLES = {"agent": "Agent", "intern": "Intern", "sv": "SV", "sem": "SEM", "som": "SOM", "pom": "POM", "lead": "Lead"}
RECENT_DAYS = 30


def yy_date(token: str) -> str | None:
    m = re.fullmatch(r"(\d{2})\.(\d{1,2})\.(\d{1,2})", (token or "").strip())
    if not m:
        return None
    try:
        return date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def role_of(token: str) -> str:
    return ROLES.get(token.strip().lower(), token.strip())


def parse_roster(text: str, kind: str) -> list[dict]:
    """kind: 'leavers' 또는 'current'. 한 줄 = 한 입사 기록."""
    out = []
    for line in text.splitlines():
        t = line.split()
        if len(t) < 4 or t[0] == "이름":
            continue
        if kind == "leavers":            # 이름 직책 팀 입사일 [퇴사일]
            name, role, team, hire = t[0], role_of(t[1]), t[2], yy_date(t[3])
            raw = t[4] if len(t) > 4 else ""
            leave = yy_date(raw)
        else:                            # 이름 팀 직책 … 입사일
            name, team, role, hire = t[0], t[1], role_of(t[2]), yy_date(t[-1])
            raw, leave = "", None
        if hire:
            out.append({"name": nfc(name), "role": role, "team": team, "hire": hire, "leave": leave,
                        "leave_raw": raw, "status": kind})
    return out


def last_call_date(conn, agent_id: int) -> str | None:
    r = conn.execute("SELECT MAX(started_at) FROM calls WHERE agent_id = ?", (agent_id,)).fetchone()
    return r[0][:10] if r and r[0] else None


def last_order_date(conn, agent_id: int) -> str | None:
    r = conn.execute("SELECT MAX(ordered_at) FROM install_status WHERE agent_id = ?", (agent_id,)).fetchone()
    return r[0][:10] if r and r[0] else None


def apply(conn, rows: list[dict], today: datetime | None = None) -> dict:
    today = today or datetime.now()
    ids = {nfc(r["name"]): r["id"] for r in conn.execute("SELECT id, name FROM agents").fetchall()}
    by = defaultdict(list)
    for r in rows:
        by[r["name"]].append(r)
    since = (today - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%d")
    rep = {"updated": 0, "not_in_data": [], "estimated": [], "unknown": [], "bad_leave": [], "rehired": [], "no_roster": []}
    for name, rs in by.items():
        if name not in ids:
            rep["not_in_data"].append(name)
            continue
        aid = ids[name]
        rs.sort(key=lambda r: r["hire"])
        if len(rs) > 1:
            rep["rehired"].append(name)
        stints = []
        for i, r in enumerate(rs):
            leave, basis = r["leave"], ("입력" if r["leave"] else None)
            if r["leave_raw"] and not r["leave"]:
                rep["bad_leave"].append(f"{name}: '{r['leave_raw']}'")
            if r["status"] == "leavers" and not leave:
                nxt = rs[i + 1] if i + 1 < len(rs) else None
                if nxt:
                    leave = (date.fromisoformat(nxt["hire"]) - timedelta(days=1)).isoformat()
                    basis = "재입사 전날로 가정"
                else:
                    last = last_call_date(conn, aid)
                    order = last_order_date(conn, aid)
                    if last and last >= r["hire"]:
                        leave, basis = last, "마지막 녹취로 추정"
                        rep["estimated"].append(f"{name}: {last} (녹취)")
                    elif order and order >= r["hire"]:
                        leave, basis = order, "마지막 접수로 추정"
                        rep["estimated"].append(f"{name}: {order} (접수)")
                    else:
                        basis = "미상"
                        rep["unknown"].append(name)
            if leave and leave < r["hire"]:
                leave, basis = None, "미상"
            stints.append((r, leave, basis))
        latest, leave, basis = stints[-1]
        status = "재직" if latest["status"] == "current" else "퇴사"
        if status == "재직":
            recent = conn.execute("SELECT MAX(ordered_at) FROM install_status WHERE agent_id = ?", (aid,)).fetchone()[0]
            active = 1 if latest["role"] == "Agent" or (recent and recent[:10] >= since) else 0
        else:
            active = 0
        conn.execute("UPDATE agents SET hire_date = ?, leave_date = ?, team = ?, role = ?, employment_status = ?, "
                     "leave_basis = ?, active = ? WHERE id = ?",
                     (latest["hire"], leave, latest["team"], latest["role"], status, basis, active, aid))
        conn.execute("DELETE FROM agent_stints WHERE agent_id = ?", (aid,))
        for r, lv, b in stints:
            conn.execute("INSERT INTO agent_stints(agent_id, hire_date, leave_date, leave_basis, team, role) VALUES (?, ?, ?, ?, ?, ?)",
                         (aid, r["hire"], lv, b, r["team"], r["role"]))
        rep["updated"] += 1
    rep["no_roster"] = sorted(n for n in ids if n not in by)
    conn.commit()
    return rep


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--leavers", required=True)
    ap.add_argument("--current", required=True)
    a = ap.parse_args()
    rows = parse_roster(Path(a.leavers).read_text(encoding="utf-8"), "leavers") + parse_roster(Path(a.current).read_text(encoding="utf-8"), "current")
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(Path(__file__).resolve().parent.parent / "data" / "cti.db")
    conn = connect(target)
    r = apply(conn, rows)
    print(f"명단 {len(rows)}줄 읽음 · 상담원 {r['updated']}명 반영")
    print(f"재입사(입사 기록이 둘 이상): {', '.join(r['rehired']) or '없음'}")
    print(f"녹취·접수로 퇴사일 추정 {len(r['estimated'])}명: {'; '.join(r['estimated']) or '없음'}")
    print(f"퇴사일을 알 수 없어 '미상'(활동 0) {len(r['unknown'])}명: {', '.join(r['unknown']) or '없음'}")
    print(f"퇴사일 칸이 날짜가 아님: {'; '.join(r['bad_leave']) or '없음'}")
    print(f"우리 상담원 목록에 없는 이름(통화·접수 데이터 없음) {len(r['not_in_data'])}명")
    print(f"명단에 없는 우리 상담원: {', '.join(r['no_roster']) or '없음'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
