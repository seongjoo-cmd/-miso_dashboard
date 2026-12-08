"""미소 분석 '관리' 화면(miso-analytics.pages.dev/#/admin) 데이터 MCP 서버. 읽기 전용, stdio, 표준 라이브러리만.

실행: python -m cti.mcp_server
데이터: site/data/ 의 uploads.json(업로드 현황)·status.json(적재 상태)·*.parquet(분석 도구의 모든 표).
        매일 적재·30분 갱신 때 이 맥에서 만들어지는 파일을 읽는다. 다른 위치면 MISO_SITE_DATA 로 지정.
SQL 조회(query_sql)는 DuckDB 가 필요하다(없으면 그 도구만 안내 메시지를 돌려준다). 읽기 전용·SELECT 만.
고객 전체 번호는 데이터에 없다(번호 해시와 고객 ID 만).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL = "2024-11-05"
KINDS = ("calls", "sms", "rec")
KIND_KO = {"calls": "콜로그", "sms": "문자", "rec": "녹취"}


def _dir() -> Path:
    return Path(os.environ.get("MISO_SITE_DATA", ROOT / "site" / "data"))


def _load(name: str) -> dict:
    p = _dir() / name
    if not p.exists():
        raise FileNotFoundError(f"{p} 가 없어요. 일일 적재(scripts/refresh_uploads.sh) 뒤에 생겨요.")
    return json.loads(p.read_text(encoding="utf-8"))


def _problem(a: dict) -> bool:
    return any(a[k]["state"] != "ok" or (a[k].get("history") or {}).get("ongoing") for k in KINDS)


def _brief(a: dict) -> dict:
    out = {"name": a["name"], "team": a.get("team"), "role": a.get("role"), "active": a["active"],
           "employment": a.get("employment")}
    for k in KINDS:
        x, h = a[k], a[k].get("history") or {}
        out[k] = {"state": x["state"], "last": x.get("last"), "missing_days_recent": x.get("missing", []),
                  "upload_rate_pct": h.get("rate"), "missing_days_total": h.get("missing_days"),
                  "longest_gap_days": h.get("longest"), "gap_ongoing": h.get("ongoing")}
    return out


def _agents(u: dict, a: dict) -> list[dict]:
    rows = u["agents"]
    if a.get("active_only", True):
        rows = [x for x in rows if x["active"]]
    if a.get("problems_only"):
        rows = [x for x in rows if _problem(x)]
    if a.get("team"):
        rows = [x for x in rows if x.get("team") == a["team"]]
    if a.get("name"):
        rows = [x for x in rows if a["name"] in x["name"]]
    return rows


_DB = {"mtime": None, "con": None}


def _con():
    """parquet 표를 메모리에 올리고 파일·설정 접근을 잠근 DuckDB 연결. 적재가 새로 되면 다시 올린다."""
    try:
        import duckdb
    except ImportError:
        raise RuntimeError("DuckDB 가 필요해요: 이 MCP 를 실행하는 파이썬에 pip install duckdb")
    d = _dir()
    files = sorted(d.glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"{d} 에 parquet 파일이 없어요.")
    mt = max(f.stat().st_mtime for f in files)
    if _DB["con"] is None or _DB["mtime"] != mt:
        con = duckdb.connect(":memory:")
        for f in files:
            con.execute(f'CREATE TABLE "{f.stem}" AS SELECT * FROM read_parquet(?)', [str(f)])
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        _DB["con"], _DB["mtime"] = con, mt
    return _DB["con"]


def _query(sql: str, limit: int) -> dict:
    sql = sql.strip().rstrip(";").strip()
    if ";" in sql or not sql.lower().startswith(("select", "with", "from", "describe", "show", "summarize")):
        raise ValueError("SELECT(또는 WITH) 문 한 개만 실행할 수 있어요.")
    limit = max(1, min(int(limit or 200), 5000))
    cur = _con().execute(f"SELECT * FROM ({sql}) LIMIT {limit + 1}")
    cols = [c[0] for c in cur.description]
    rows = cur.fetchall()
    more = len(rows) > limit
    return {"columns": cols, "rows": [[str(v) if not isinstance(v, (int, float, str, bool, type(None))) else v
                                       for v in r] for r in rows[:limit]],
            "row_count": min(len(rows), limit), "truncated": more}


_FILTERS = {
    "active_only": {"type": "boolean", "description": "활동 중인 상담원만(기본 true)"},
    "problems_only": {"type": "boolean", "description": "지연·중단·없음·진행 중 빠짐이 있는 상담원만"},
    "team": {"type": "string", "description": "Self | Cross | Retention …"},
    "name": {"type": "string", "description": "이름에 포함된 글자"},
}
TOOLS = [
    {"name": "upload_summary", "description": "관리 화면 맨 위 카드: 기준일, 집계 시점, 콜로그·문자·녹취별 정상/지연/중단/없음 인원(활동 상담원 기준), 일일 적재 상태.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_agent_uploads", "description": "상담원별 업로드 현황 표(콜로그·문자·녹취의 상태, 마지막 업로드, 업로드율, 빠진 일수).",
     "inputSchema": {"type": "object", "properties": _FILTERS}},
    {"name": "get_agent_upload_detail", "description": "상담원 한 명의 빠진 기간 전체 이력과 최근 14일 날짜별 업로드(녹취는 건수).",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string", "description": "상담원 이름(정확히)"}},
                     "required": ["name"]}},
    {"name": "get_leave_check", "description": "휴무·연차 점검: 근무 스케줄과 녹취를 맞춰 설명되지 않는 결근 후보.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_tables", "description": "분석 도구의 표 목록(건수·열·기간·용량). SQL 을 쓰기 전에 열 이름을 확인할 때 쓴다.",
     "inputSchema": {"type": "object", "properties": {"table": {"type": "string", "description": "하나만 보려면 표 이름"}}}},
    {"name": "query_sql", "description": "분석 도구의 모든 표(calls, call_log, messages, agents, order_funnel, hubspot_deals …)에 DuckDB SQL 을 실행한다. "
     "SELECT 만 가능. 시각 열은 글자('YYYY-MM-DD HH:MM:SS')라서 ::TIMESTAMP 로 바꿔 쓴다. 결과는 기본 200행(최대 5000).",
     "inputSchema": {"type": "object", "properties": {"sql": {"type": "string"}, "limit": {"type": "integer"}},
                     "required": ["sql"]}},
    {"name": "get_load_status", "description": "일일 적재 상태(마지막 실행, 데이터 기준일, 단계별 성공·소요 시간, 실패 목록).",
     "inputSchema": {"type": "object", "properties": {}}},
]


def call_tool(name: str, a: dict):
    if name == "get_load_status":
        return _load("status.json")
    if name == "list_tables":
        m = _load("manifest.json")
        t = m["tables"]
        if a.get("table"):
            if a["table"] not in t:
                raise ValueError(f"없는 표예요. 있는 표: {', '.join(t)}")
            t = {a["table"]: t[a["table"]]}
        return {"built_at": m.get("built_at"), "tables": t}
    if name == "query_sql":
        return _query(a.get("sql", ""), a.get("limit", 200))
    u = _load("uploads.json")
    if name == "upload_summary":
        base = [x for x in u["agents"] if x["active"]]
        cards = {}
        for k in KINDS:
            c = {"ok": 0, "late": 0, "stopped": 0, "none": 0}
            for x in base:
                c[x[k]["state"]] += 1
            cards[KIND_KO[k]] = c
        status = None
        try:
            s = _load("status.json")
            status = {"ran_at": s.get("ran_at"), "data_through": s.get("data_through"), "ok": s.get("ok"),
                      "failed": s.get("failed")}
        except FileNotFoundError:
            pass
        lc = u.get("leave_check") or {}
        return {"generated_at": u["generated_at"], "yesterday": u["yesterday"], "active_agents": len(base),
                "by_kind": cards, "problem_agents": [x["name"] for x in base if _problem(x)],
                "load_status": status, "leave_check_rate_pct": lc.get("rate"),
                "leave_check_unexplained": lc.get("unexplained")}
    if name == "list_agent_uploads":
        return {"generated_at": u["generated_at"], "agents": [_brief(x) for x in _agents(u, a)]}
    if name == "get_agent_upload_detail":
        hits = [x for x in u["agents"] if x["name"] == a.get("name")]
        if not hits:
            raise ValueError("그 이름의 상담원이 없어요.")
        x = hits[0]
        return {**_brief(x), "dates": u["dates"],
                "by_date": {KIND_KO[k]: x[k].get("by_date") for k in KINDS},
                "gaps": {KIND_KO[k]: (x[k].get("history") or {}).get("gaps", []) for k in KINDS}}
    if name == "get_leave_check":
        return u.get("leave_check") or {}
    raise KeyError(name)


def handle(msg: dict) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # 알림은 응답하지 않는다
        return None

    def ok(result): return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        return ok({"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                   "serverInfo": {"name": "miso-analytics-admin", "version": "1.0.0"}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            data = call_tool(p.get("name", ""), p.get("arguments") or {})
            return ok({"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]})
        except KeyError:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"알 수 없는 도구: {p.get('name')}"}}
        except Exception as e:  # 도구 오류는 결과로 돌려줘 모델이 읽을 수 있게 한다
            return ok({"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"지원하지 않는 메서드: {method}"}}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            resp = handle(json.loads(line))
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
