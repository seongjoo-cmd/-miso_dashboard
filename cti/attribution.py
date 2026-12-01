"""계약 딜을 어느 상담원 성과로 볼지 정한다(deal_attribution).

규칙(2026-11-30 사용자 결정): 계약 완료 시각 이전에 그 고객과 마지막으로 접촉한 상담원.
- 접촉 = 연결된 통화(통화시간 > 0, 녹취·콜로그 모두) 또는 상담원이 보낸 문자.
- 부재중 통화·고객이 보낸 문자는 후보가 아니다.
- 가장 최근 접촉이 이기고, 시각이 같으면 통화가 문자보다 먼저다.
- 기간 제한은 두지 않는다. 대신 마지막 접촉 → 계약일 간격(gap_days)을 남겨 나중에 걸러 볼 수 있게 한다.
- 접촉이 하나도 없으면 agent_id 는 NULL, basis 는 'none'. (허브스팟 담당자 → 상담원 매핑이 생기면 'deal_owner' 로 채운다)
딜 1건에 번호가 여러 개일 수 있으니 그 번호들 중 어디든 접촉했으면 같은 딜의 접촉으로 본다.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

_FMT = "%Y-%m-%d %H:%M:%S"


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _last_touch(conn, keys: list[str], before: str) -> tuple[int, str, str, str] | None:
    """(agent_id, 접촉 시각, 근거 'call'|'sms', 접촉한 고객 키). 계약 시각 이후는 제외."""
    m = _marks(len(keys))
    rows = conn.execute(
        f"SELECT agent_id, started_at AS at, 'call' AS basis, customer_key FROM calls "
        f"WHERE customer_key IN ({m}) AND duration_sec > 0 AND started_at <= ? "
        f"UNION ALL "
        f"SELECT agent_id, started_at, 'call', customer_key FROM call_log "
        f"WHERE customer_key IN ({m}) AND duration_sec > 0 AND started_at <= ? "
        f"UNION ALL "
        f"SELECT agent_id, sent_at, 'sms', customer_key FROM messages "
        f"WHERE customer_key IN ({m}) AND box = 2 AND sent_at <= ?",
        [*keys, before, *keys, before, *keys, before]).fetchall()
    if not rows:
        return None
    # 가장 늦은 시각, 같으면 통화('call') 우선
    best = max(rows, key=lambda r: (r["at"], r["basis"] == "call"))
    return best["agent_id"], best["at"], best["basis"], best["customer_key"]


def _installed_at(conn, keys: list[str]) -> str | None:
    """백메가에서 개통(설치 완료)된 시각. 휴대폰·연락처 어느 쪽 번호로든 찾는다."""
    m = _marks(len(keys))
    row = conn.execute(
        f"SELECT MIN(opened_at) FROM install_status WHERE status = '설치완료' "
        f"AND (customer_key IN ({m}) OR alt_customer_key IN ({m}))", [*keys, *keys]).fetchone()
    return row[0] if row and row[0] else None


def _gap_days(touched_at: str, contracted_at: str) -> float | None:
    try:
        d = datetime.strptime(contracted_at[:19], _FMT) - datetime.strptime(touched_at[:19], _FMT)
    except ValueError:
        return None
    return round(max(d.total_seconds(), 0) / 86400, 2)


def recompute(conn) -> dict:
    """hubspot_deals 의 모든 딜을 다시 계산해 deal_attribution 에 넣는다(기준을 바꿔도 다시 돌리면 된다)."""
    deals: dict[str, dict] = {}
    for r in conn.execute("SELECT deal_id, customer_key, contracted_at FROM hubspot_deals "
                          "WHERE contracted_at IS NOT NULL ORDER BY deal_id, customer_key").fetchall():
        d = deals.setdefault(r["deal_id"], {"keys": [], "at": r["contracted_at"]})
        d["keys"].append(r["customer_key"])
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    counts = {"call": 0, "sms": 0, "none": 0}
    for deal_id, d in deals.items():
        t = _last_touch(conn, d["keys"], d["at"])
        agent_id, touched_at, basis, key = t if t else (None, None, "none", d["keys"][0])
        counts[basis] += 1
        conn.execute(
            "INSERT INTO deal_attribution(deal_id, customer_key, contracted_at, agent_id, basis, touched_at, "
            "gap_days, installed_at, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(deal_id) DO UPDATE SET customer_key = excluded.customer_key, "
            "contracted_at = excluded.contracted_at, agent_id = excluded.agent_id, basis = excluded.basis, "
            "touched_at = excluded.touched_at, gap_days = excluded.gap_days, "
            "installed_at = excluded.installed_at, computed_at = excluded.computed_at",
            (deal_id, key, d["at"], agent_id, basis, touched_at,
             _gap_days(touched_at, d["at"]) if touched_at else None, _installed_at(conn, d["keys"]), now))
    conn.commit()
    return {"deals": len(deals), **counts}


def _days(a: str, b: str) -> float | None:
    try:
        d = datetime.strptime(b[:19], _FMT) - datetime.strptime(a[:19], _FMT)
    except ValueError:
        return None
    return round(d.total_seconds() / 86400, 2)


def recompute_orders(conn) -> dict:
    """백메가 접수(install_status) 한 건마다 접수 전의 통화·문자를 모아 order_funnel 에 넣는다.
    접수일시를 계약 시점으로 보고, 담당 상담원은 백메가 담당자(agent_id)다. 마지막 접촉자와 같은지도 남긴다(agent_matches)."""
    base = ("SELECT customer_key FROM install_status WHERE customer_key <> '' "
            "UNION SELECT alt_customer_key FROM install_status WHERE alt_customer_key <> ''")
    # 같은 고객(customer_phones)의 다른 번호도 함께 본다 — 번호가 바뀐 고객의 예전 통화까지 센다
    keys_sql = (f"{base} UNION SELECT customer_key FROM customer_phones WHERE customer_id IN "
                f"(SELECT customer_id FROM customer_phones WHERE customer_key IN ({base}))")
    cid_of: dict[str, int] = {}
    keys_of: dict[int, list] = defaultdict(list)
    for r in conn.execute(f"SELECT customer_key, customer_id FROM customer_phones WHERE customer_key IN ({keys_sql})"):
        cid_of[r["customer_key"]] = r["customer_id"]
        keys_of[r["customer_id"]].append(r["customer_key"])
    calls, sms, logs = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in conn.execute(f"SELECT customer_key, started_at, duration_sec, agent_id FROM calls "
                          f"WHERE duration_sec > 0 AND customer_key IN ({keys_sql})").fetchall():
        calls[r["customer_key"]].append((r["started_at"], r["duration_sec"], r["agent_id"]))
    for r in conn.execute(f"SELECT customer_key, sent_at, agent_id FROM messages "
                          f"WHERE box = 2 AND customer_key IN ({keys_sql})").fetchall():
        sms[r["customer_key"]].append((r["sent_at"], r["agent_id"]))
    for r in conn.execute(f"SELECT customer_key, started_at, agent_id FROM call_log "
                          f"WHERE call_type = 2 AND customer_key IN ({keys_sql})").fetchall():
        logs[r["customer_key"]].append((r["started_at"], r["agent_id"]))
    deals = defaultdict(list)   # 고객 번호 → [(딜 생성 시각, deal_id, deal_source, lead_type)]
    for r in conn.execute(f"SELECT customer_key, created_at, deal_id, deal_source, lead_type FROM hubspot_deals "
                          f"WHERE created_at IS NOT NULL AND customer_key IN ({keys_sql})").fetchall():
        deals[r["customer_key"]].append((r["created_at"], r["deal_id"], r["deal_source"], r["lead_type"]))
    has_log = {r[0] for r in conn.execute("SELECT DISTINCT agent_id FROM call_log").fetchall()}
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    n = 0
    for o in conn.execute("SELECT order_ref, customer_key, alt_customer_key, agent_id, status, ordered_at, opened_at "
                          "FROM install_status WHERE ordered_at IS NOT NULL").fetchall():
        keys = [k for k in dict.fromkeys((o["customer_key"], o["alt_customer_key"])) if k]
        for k in list(keys):
            keys += keys_of.get(cid_of.get(k), [])
        keys = list(dict.fromkeys(keys))
        at = o["ordered_at"]
        cs = sorted(x for k in keys for x in calls.get(k, []) if x[0] <= at)
        ms = sorted(x for k in keys for x in sms.get(k, []) if x[0] <= at)
        touches = sorted([(t, a, "call") for t, _, a in cs] + [(t, a, "sms") for t, a in ms],
                         key=lambda x: (x[0], x[2] == "call"))
        last = touches[-1] if touches else None
        attempts = (sum(1 for k in keys for x in logs.get(k, []) if x[0] <= at)
                    if o["agent_id"] in has_log else None)
        first = cs[0][0] if cs else None
        cand = sorted(d for k in keys for d in deals.get(k, []) if d[0] <= at)   # 접수 전에 만들어진 딜 중 가장 최근 것
        deal = cand[-1] if cand else (None, None, None, None)
        conn.execute(
            "INSERT INTO order_funnel(order_ref, customer_key, agent_id, status, ordered_at, opened_at, first_call_at, "
            "calls_before, talk_sec_before, sms_sent_before, attempts_logged, agents_involved, last_touch_agent_id, "
            "last_touch_at, last_touch_basis, agent_matches, days_first_call_to_order, days_order_to_open, deal_id, deal_source, lead_type, computed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(order_ref) DO UPDATE SET customer_key = excluded.customer_key, agent_id = excluded.agent_id, "
            "status = excluded.status, ordered_at = excluded.ordered_at, opened_at = excluded.opened_at, "
            "first_call_at = excluded.first_call_at, calls_before = excluded.calls_before, "
            "talk_sec_before = excluded.talk_sec_before, sms_sent_before = excluded.sms_sent_before, "
            "attempts_logged = excluded.attempts_logged, agents_involved = excluded.agents_involved, "
            "last_touch_agent_id = excluded.last_touch_agent_id, last_touch_at = excluded.last_touch_at, "
            "last_touch_basis = excluded.last_touch_basis, agent_matches = excluded.agent_matches, "
            "days_first_call_to_order = excluded.days_first_call_to_order, "
            "days_order_to_open = excluded.days_order_to_open, deal_id = excluded.deal_id, "
            "deal_source = excluded.deal_source, lead_type = excluded.lead_type, computed_at = excluded.computed_at",
            (o["order_ref"], o["customer_key"], o["agent_id"], o["status"], at, o["opened_at"], first,
             len(cs), sum(x[1] for x in cs), len(ms), attempts, len({t[1] for t in touches}),
             last[1] if last else None, last[0] if last else None, last[2] if last else None,
             (1 if last[1] == o["agent_id"] else 0) if last and o["agent_id"] else None,
             _days(first, at) if first else None, _days(at, o["opened_at"]) if o["opened_at"] else None,
             deal[1], deal[2], deal[3], now))
        n += 1
    conn.commit()
    return {"orders": n}
