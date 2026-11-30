"""후처리 기록(after_work)을 보낸 문자로 채운다.

문자는 통화 직후 보내는 안내·링크 발송(통화연계)인지, 따로 다시 연락한 것(단독)인지 가른다.
기준: 같은 상담원이 같은 고객과 한 연결 통화(통화시간 > 0)가 끝난 뒤 window 분 안에 보낸 문자 = 통화연계.
window 는 settings.after_work_window_min(기본 15분). 바꾼 뒤 recompute 를 다시 돌리면 된다.
문자 내용은 저장돼 있지 않아 종류(안내·링크 등)는 알 수 없다.
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import datetime, timedelta

from .db import get_setting

_FMT = "%Y-%m-%d %H:%M:%S"
LOOKBACK = timedelta(hours=24)   # 이보다 오래된 통화는 '직전 통화'로 보지 않는다


def window_min(conn) -> int:
    try:
        return max(int(get_setting(conn, "after_work_window_min") or 15), 1)
    except (TypeError, ValueError):
        return 15


def recompute(conn, window: int | None = None) -> dict:
    win = (window or window_min(conn)) * 60
    ends: dict[tuple, list] = defaultdict(list)   # (상담원, 고객) → [(통화 끝난 시각, 문자열)]
    for r in conn.execute("SELECT agent_id, customer_key, started_at, duration_sec FROM calls "
                          "WHERE duration_sec > 0 AND customer_key <> ''").fetchall():
        end = datetime.strptime(r["started_at"][:19], _FMT) + timedelta(seconds=r["duration_sec"])
        ends[(r["agent_id"], r["customer_key"])].append(end)
    for v in ends.values():
        v.sort()
    rows, link = [], {"통화연계": 0, "단독": 0}
    for m in conn.execute("SELECT agent_id, customer_key, sent_at FROM messages WHERE box = 2").fetchall():
        sent = datetime.strptime(m["sent_at"][:19], _FMT)
        v = ends.get((m["agent_id"], m["customer_key"])) if m["customer_key"] else None
        gap = prev = None
        if v:
            i = bisect.bisect_right(v, sent) - 1   # 문자 이전에 끝난 가장 가까운 통화
            if i >= 0 and sent - v[i] <= LOOKBACK:
                gap, prev = int((sent - v[i]).total_seconds()), v[i].strftime(_FMT)
        kind = "통화연계" if gap is not None and gap <= win else "단독"
        link[kind] += 1
        rows.append((m["agent_id"], "문자", m["sent_at"], m["customer_key"], kind, gap, prev))
    conn.execute("DELETE FROM after_work WHERE kind = '문자'")
    conn.executemany("INSERT OR IGNORE INTO after_work(agent_id, kind, started_at, customer_key, link, gap_sec, "
                     "call_ended_at) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return {"messages": len(rows), "window_min": win // 60, **link}
