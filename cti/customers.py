"""고객 마스터: 전화번호 해시(customer_key)들을 '고객 한 명'(customer_id)으로 묶는다.

- 처음 보는 번호는 새 고객이 된다(ensure).
- 같은 사람이라는 증거가 있으면 합친다(link): 백메가 접수에 휴대폰·연락처가 둘 다 적힌 경우,
  허브스팟 한 연락처의 phone·mobilephone, 그리고 허브스팟 연락처 ID가 같은데 번호만 바뀐 경우.
- 이름·주소 같은 개인정보로는 합치지 않는다. 합치기는 위 증거로만 한다.
- customer_id 는 번호와 무관한 임의의 값이라 공유 DB 에 넣어도 번호를 알 수 없다.
"""
from __future__ import annotations

from datetime import datetime

# 번호 해시가 들어 있는 (표, 열)
KEY_COLUMNS = [("calls", "customer_key"), ("call_log", "customer_key"), ("messages", "customer_key"),
               ("install_status", "customer_key"), ("install_status", "alt_customer_key"),
               ("hubspot_deals", "customer_key"), ("hubspot_contracts", "customer_key")]


def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _next_id(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(customer_id), 0) FROM customers").fetchone()[0] + 1


def ensure(conn, keys, source: str = "seen") -> int:
    """아직 고객이 없는 번호마다 새 고객을 만든다. 새로 만든 수를 돌려준다."""
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return 0
    known = {r[0] for r in conn.execute("SELECT customer_key FROM customer_phones").fetchall()}
    new = [k for k in keys if k not in known]
    nid, now = _next_id(conn), _now()
    conn.executemany("INSERT INTO customers(customer_id, created_at) VALUES (?, ?)",
                     [(nid + i, now) for i in range(len(new))])
    conn.executemany("INSERT INTO customer_phones(customer_key, customer_id, source, first_seen) VALUES (?, ?, ?, ?)",
                     [(k, nid + i, source, now) for i, k in enumerate(new)])
    return len(new)


def link(conn, keys, source: str, contact_id: str | None = None) -> int:
    """keys 가 한 고객의 번호들이라고 알려 준다. 이미 다른 고객으로 나뉘어 있으면 합친다(번호가 가장 작은 고객이 남음)."""
    keys = [k for k in dict.fromkeys(keys) if k]
    ensure(conn, keys, source)
    ids = {conn.execute("SELECT customer_id FROM customer_phones WHERE customer_key = ?", (k,)).fetchone()[0]
           for k in keys}
    if contact_id:
        row = conn.execute("SELECT customer_id FROM customers WHERE hubspot_contact_id = ?", (str(contact_id),)).fetchone()
        if row:
            ids.add(row[0])
    if not ids:
        return 0
    keep = min(ids)
    for other in sorted(ids - {keep}):
        oc = conn.execute("SELECT hubspot_contact_id FROM customers WHERE customer_id = ?", (other,)).fetchone()
        conn.execute("UPDATE customer_phones SET customer_id = ?, source = ? WHERE customer_id = ?", (keep, source, other))
        conn.execute("DELETE FROM customers WHERE customer_id = ?", (other,))
        if oc and oc[0]:
            conn.execute("UPDATE customers SET hubspot_contact_id = ? WHERE customer_id = ? AND hubspot_contact_id IS NULL",
                         (oc[0], keep))
    if contact_id:
        conn.execute("UPDATE customers SET hubspot_contact_id = ? WHERE customer_id = ? AND hubspot_contact_id IS NULL",
                     (str(contact_id), keep))
    return len(ids) - 1


def rebuild(conn) -> dict:
    """DB 에 나온 모든 번호 해시에 고객을 만들고, 백메가에 번호가 둘 적힌 접수를 합친다. 다시 돌려도 안전하다."""
    keys: set[str] = set()
    for table, col in KEY_COLUMNS:
        keys.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL AND {col} <> ''").fetchall())
    created = ensure(conn, sorted(keys), "seen")
    merged = 0
    for r in conn.execute("SELECT DISTINCT customer_key, alt_customer_key FROM install_status "
                          "WHERE customer_key <> '' AND alt_customer_key <> ''").fetchall():
        merged += link(conn, [r["customer_key"], r["alt_customer_key"]], "baekmega")
    conn.commit()
    c = conn.execute("SELECT (SELECT COUNT(*) FROM customers), (SELECT COUNT(*) FROM customer_phones)").fetchone()
    return {"created": created, "merged": merged, "customers": c[0], "phones": c[1]}
