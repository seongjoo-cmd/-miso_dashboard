"""상담원 폰이 드라이브 폴더에 올리는 콜로그·문자 백업과 녹취가 제때 올라오는지 점검해 uploads.json 으로 만든다. 웹의 '관리' 메뉴가 읽는다.

    python -m scripts.upload_health [--sync-root <드라이브 폴더>] [--out site/data/uploads.json]

점검 내용(상담원 × 콜로그·문자·녹취)
- 마지막 업로드 시각: 폴더의 calls-<시각>.xml · sms-<시각>.xml 파일 이름. 문자는 끝이 닫힌 '완전한' 파일 기준이고, 최신 파일이 불완전하면 따로 표시한다.
- 상태: 정상(어제 이후에 올라옴) · 지연(1~2일 늦음) · 중단(3일 이상) · 없음(파일이 없음)
- 최근 14일 중 파일이 없는 날짜(= 업로드가 빠진 날). 입사 전·첫 업로드 전·퇴사 후는 세지 않는다.
- 녹취는 DB 의 날짜별 건수로 보고, 평일에 0건인 날을 빠진 날로 본다.
DB 는 CTI_DB, 드라이브 폴더는 CTI_DRIVE_ROOT(또는 --sync-root).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti.baekmega import nfc  # noqa: E402
from cti.db import connect  # noqa: E402
from scripts import load_drive_logs as L  # noqa: E402

WINDOW = 14
ORDER = {"stopped": 0, "none": 1, "late": 2, "ok": 3}


def classify(last: date | None, yesterday: date) -> str:
    if last is None:
        return "none"
    behind = (yesterday - last).days
    return "ok" if behind <= 0 else "late" if behind <= 2 else "stopped"


def window(today: date) -> list[str]:
    return [(today - timedelta(days=i)).isoformat() for i in range(WINDOW - 1, -1, -1)]


def history(by: dict, start: str | None, yesterday: date, leave: str | None, weekdays_only: bool = False) -> dict:
    """첫 업로드(입사)일부터 어제까지 전체 이력에서 빠진 기간(연속 구간)과 업로드율을 구한다.
    주말은 녹취만 건너뛴다(건너뛴 날은 구간을 끊지 않는다). 퇴사 후 날짜는 세지 않는다."""
    if not start:
        return {"gaps": [], "missing_days": 0, "ok_days": 0, "rate": None, "longest": 0, "ongoing": False, "since": None}
    end = min(x for x in (yesterday.isoformat(), leave) if x)
    gaps, cur, ok, miss, last_ds = [], None, 0, 0, None
    d = date.fromisoformat(start)
    while d.isoformat() <= end:
        ds = d.isoformat()
        if not (weekdays_only and d.weekday() >= 5):
            last_ds = ds
            if by.get(ds, 0):
                ok += 1
                cur = None
            else:
                miss += 1
                if cur is None:
                    cur = [ds, ds, 0]
                    gaps.append(cur)
                cur[1] = ds
                cur[2] += 1                                               # 빠진 날 수(주말 제외)
        d += timedelta(days=1)
    total = ok + miss
    return {"gaps": [{"from": g[0], "to": g[1], "days": g[2]} for g in gaps], "missing_days": miss, "ok_days": ok,
            "rate": round(ok * 100 / total) if total else None, "longest": max((g[2] for g in gaps), default=0),
            "ongoing": bool(gaps) and gaps[-1][1] == last_ds, "since": start}


def file_source(files: list[tuple[datetime, str]], dates: list[str], yesterday: date, hire: str | None, leave: str | None,
                last_override: datetime | None = None) -> dict:
    by = Counter(ts.date().isoformat() for ts, _ in files)
    newest = max((ts for ts, _ in files), default=None)
    last = last_override or newest
    first = min((ts.date().isoformat() for ts, _ in files), default=None)
    start = max(x for x in (first, hire) if x) if first else None          # 첫 업로드·입사 전은 빠진 날로 세지 않는다
    missing = [d for d in dates if start and d >= start and d <= yesterday.isoformat() and by.get(d, 0) == 0
               and not (leave and d > leave)]
    return {"last": last.strftime("%Y-%m-%d %H:%M") if last else None, "newest": newest.strftime("%Y-%m-%d %H:%M") if newest else None,
            "state": classify(last.date() if last else None, yesterday), "by_date": {d: by.get(d, 0) for d in dates}, "missing": missing,
            "history": history(by, start, yesterday, leave)}


def recording_source(conn, agent_id: int, dates: list[str], yesterday: date, hire: str | None, leave: str | None) -> dict:
    rows = conn.execute("SELECT substr(started_at, 1, 10) AS d, COUNT(*) AS n FROM calls WHERE agent_id = ? AND started_at >= ? GROUP BY 1",
                        (agent_id, dates[0])).fetchall()
    by = {r["d"]: r["n"] for r in rows}
    last = conn.execute("SELECT MAX(started_at) FROM calls WHERE agent_id = ?", (agent_id,)).fetchone()[0]
    first = conn.execute("SELECT MIN(substr(started_at, 1, 10)) FROM calls WHERE agent_id = ?", (agent_id,)).fetchone()[0]
    start = max(x for x in (first, hire) if x) if first else None
    weekday = lambda d: date.fromisoformat(d).weekday() < 5
    missing = [d for d in dates if start and d >= start and d <= yesterday.isoformat() and weekday(d) and by.get(d, 0) == 0
               and not (leave and d > leave)]
    all_by = {r["d"]: r["n"] for r in conn.execute("SELECT substr(started_at, 1, 10) AS d, COUNT(*) AS n FROM calls WHERE agent_id = ? GROUP BY 1",
                                                   (agent_id,)).fetchall()}
    return {"last": last[:16] if last else None, "state": classify(date.fromisoformat(last[:10]) if last else None, yesterday),
            "by_date": {d: by.get(d, 0) for d in dates}, "missing": missing,
            "history": history(all_by, start, yesterday, leave, weekdays_only=True)}


def build(conn, root: Path, today: date | None = None, now: datetime | None = None) -> dict:
    today = today or date.today()
    yesterday = today - timedelta(days=1)
    dates = window(today)
    out = []
    for a in conn.execute("SELECT id, name, sync_dir, team, role, active, employment_status, hire_date, leave_date FROM agents "
                          "WHERE sync_dir IS NOT NULL ORDER BY name").fetchall():
        folder = root / a["sync_dir"]
        if not folder.is_dir():
            continue
        logdir = next((folder / n for n in os.listdir(folder) if "콜로그" in nfc(n)), None)
        calls = L.stamped(logdir, "calls") if logdir else []
        sms = L.stamped(logdir, "sms") if logdir else []
        sms_last_complete, incomplete_latest = None, False
        for i, (ts, name) in enumerate(reversed(sms[-3:])):                 # 최신 파일부터 최대 3개만 끝이 닫혔는지 본다
            if L.is_complete(logdir / name):
                sms_last_complete = ts
                break
            incomplete_latest = incomplete_latest or i == 0
        hire, leave = a["hire_date"], a["leave_date"]
        sms_info = file_source(sms, dates, yesterday, hire, leave, last_override=sms_last_complete)
        sms_info["incomplete_latest"] = incomplete_latest
        log_last = conn.execute("SELECT MAX(started_at) FROM call_log WHERE agent_id = ?", (a["id"],)).fetchone()[0]
        msg_last = conn.execute("SELECT MAX(sent_at) FROM messages WHERE agent_id = ?", (a["id"],)).fetchone()[0]
        calls_info = file_source(calls, dates, yesterday, hire, leave)
        calls_info["data_last"] = log_last[:16] if log_last else None      # DB 에 들어온 마지막 통화 기록
        sms_info["data_last"] = msg_last[:16] if msg_last else None
        out.append({"name": nfc(a["name"]), "team": a["team"], "role": a["role"], "active": bool(a["active"]),
                    "employment": a["employment_status"], "calls": calls_info, "sms": sms_info,
                    "rec": recording_source(conn, a["id"], dates, yesterday, hire, leave)})
    out.sort(key=lambda x: (not x["active"], min(ORDER[x[k]["state"]] for k in ("calls", "sms", "rec")), x["name"]))
    return {"generated_at": (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"), "today": today.isoformat(), "yesterday": yesterday.isoformat(),
            "dates": dates, "agents": out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sync-root", default=os.environ.get("CTI_DRIVE_ROOT", ""))
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "site" / "data" / "uploads.json"))
    a = ap.parse_args()
    if not a.sync_root or not Path(a.sync_root).is_dir():
        print(f"드라이브 폴더를 찾을 수 없어요: {a.sync_root or '(경로 없음)'}")
        return 1
    L.allow_dataless_reads()
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(Path(__file__).resolve().parent.parent / "data" / "cti.db")
    conn = connect(target)
    data = build(conn, Path(a.sync_root))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    act = [x for x in data["agents"] if x["active"]]
    bad = sum(1 for x in act if any(x[k]["state"] != "ok" for k in ("calls", "sms", "rec")))
    print(f"업로드 현황: 활동 상담원 {len(act)}명 중 점검 필요 {bad}명 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
