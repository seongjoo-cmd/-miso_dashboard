"""백메가 접수 리스트(speed_raw 가 내려받는 엑셀 · 'RAW' 시트와 같은 내용)를 install_status 에 누적한다.

시트에는 한 달 정도만 남으니 매일 읽어 접수번호 단위로 갈아 끼우고, 진행상황이 바뀐 건 install_status_history 에 남긴다.
엑셀에는 주민번호·계좌·카드·주소가 있지만 여기서는 아래 PICK 열만 읽는다. 전화번호는 HMAC(customer_key)로만 둔다.

진행상황 정리(status):
  취소      환수일자가 있거나 진행상황이 접수취소·접수반송·해지·환수완료
  설치완료  개통일자가 있음(송금완료·정산대기·개통완료 등 포함)
  진행중    개통중·유선개통대기·승인대기중·회신요청·재접수
  접수      그 밖의 접수 상태
"""
from __future__ import annotations

import unicodedata
from datetime import date, datetime

from . import attribution, customers
from .ingest import customer_key, hash_key, parse_phone

# 읽을 열(헤더 이름). 이 밖의 열(주민번호·계좌·주소 등)은 쓰지 않는다.
PICK = ("접수번호", "등록일자", "접수일자", "진행상황", "통신사", "상품종류", "상품명", "휴대폰", "연락처",
        "개통일자", "환수일자", "정산일자", "송금일자", "담당자명", "정산진행상황")

CANCELLED = {"접수취소", "접수반송", "해지", "환수완료"}
IN_PROGRESS = {"개통중", "유선개통대기", "승인대기중", "회신요청", "재접수"}


def _time(v) -> str | None:
    """엑셀 날짜(datetime/date 또는 글자) → 'YYYY-MM-DD HH:MM:SS'. 비었으면 None."""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.isoformat(sep=" ", timespec="seconds")
    if isinstance(v, date):
        return f"{v.isoformat()} 00:00:00"
    t = str(v).strip().replace("T", " ")
    if len(t) == 10:
        t += " 00:00:00"
    return t[:19] or None


def _text(v) -> str | None:
    t = "" if v is None else str(v).strip()
    return t or None


def normalize_status(status_raw: str | None, opened_at: str | None, clawback_at: str | None) -> str:
    if clawback_at or status_raw in CANCELLED:
        return "취소"
    if opened_at:
        return "설치완료"
    if status_raw in IN_PROGRESS:
        return "진행중"
    return "접수"


def nfc(text: str) -> str:
    """맥 파일 이름은 한글이 분해돼(NFD) 있어 엑셀 이름(NFC)과 그냥은 안 맞는다."""
    return unicodedata.normalize("NFC", text)


def _key(hk: bytes, value) -> str:
    ph = parse_phone(str(value)) if value else None
    return customer_key(hk, ph[0]) if ph else ""


def ingest_records(conn, records, now: str | None = None) -> dict:
    """records: 헤더 이름 → 값 딕셔너리들. 접수번호가 같으면 덮어쓰고, 진행상황이 바뀌면 이력에 한 줄 남긴다."""
    now = now or datetime.now().isoformat(sep=" ", timespec="seconds")
    hk = hash_key(conn)
    agents = {}
    for r in conn.execute("SELECT id, name, sync_dir FROM agents").fetchall():
        agents[nfc(r["name"])] = r["id"]
        if r["sync_dir"]:
            agents.setdefault(nfc(r["sync_dir"]), r["id"])
    known = {r["order_ref"]: (r["status_raw"], r["status"]) for r in
             conn.execute("SELECT order_ref, status_raw, status FROM install_status").fetchall()}
    rows, history, new, changed, no_agent = [], [], 0, 0, set()
    seen_in_batch = set()
    for rec in records:
        ref = _text(rec.get("접수번호"))
        if not ref or ref in seen_in_batch:
            continue
        seen_in_batch.add(ref)
        raw = _text(rec.get("진행상황"))
        opened, clawback = _time(rec.get("개통일자")), _time(rec.get("환수일자"))
        status = normalize_status(raw, opened, clawback)
        k1, k2 = _key(hk, rec.get("휴대폰")), _key(hk, rec.get("연락처"))
        key, alt = (k1 or k2), (k2 if k1 and k2 != k1 else "")
        name = _text(rec.get("담당자명"))
        name = nfc(name) if name else None
        agent_id = agents.get(name) if name else None
        if name and agent_id is None:
            no_agent.add(name)
        if ref not in known:
            new += 1
            history.append((ref, raw, status, now))
        elif known[ref] != (raw, status):
            changed += 1
            history.append((ref, raw, status, now))
        rows.append((ref, key, alt, agent_id, name, _text(rec.get("통신사")), _text(rec.get("상품종류")),
                     _text(rec.get("상품명")), raw, status, _text(rec.get("정산진행상황")),
                     _time(rec.get("접수일자")), _time(rec.get("등록일자")), opened, clawback,
                     _time(rec.get("정산일자")), _time(rec.get("송금일자")), now, now))
    conn.executemany(
        "INSERT INTO install_status(order_ref, customer_key, alt_customer_key, agent_id, agent_name, carrier, "
        "product_type, product, status_raw, status, settle_status, ordered_at, registered_at, opened_at, "
        "clawback_at, settled_at, paid_at, first_seen, last_seen) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(order_ref) DO UPDATE SET customer_key = excluded.customer_key, "
        "alt_customer_key = excluded.alt_customer_key, agent_id = excluded.agent_id, "
        "agent_name = excluded.agent_name, carrier = excluded.carrier, product_type = excluded.product_type, "
        "product = excluded.product, status_raw = excluded.status_raw, status = excluded.status, "
        "settle_status = excluded.settle_status, ordered_at = excluded.ordered_at, "
        "registered_at = excluded.registered_at, opened_at = excluded.opened_at, "
        "clawback_at = excluded.clawback_at, settled_at = excluded.settled_at, paid_at = excluded.paid_at, "
        "last_seen = excluded.last_seen", rows)
    conn.executemany("INSERT INTO install_status_history(order_ref, status_raw, status, seen_at) VALUES (?, ?, ?, ?)",
                     history)
    conn.commit()
    customers.rebuild(conn)  # 새 번호는 고객으로, 번호가 둘인 접수는 합침
    attribution.recompute(conn)  # 설치완료 시각이 바뀌었을 수 있으니 귀속 표도 갱신
    attribution.recompute_orders(conn)  # 접수별 퍼널(통화·문자·리드타임)
    return {"rows": len(rows), "new": new, "changed": changed, "agents_not_found": sorted(no_agent)}
