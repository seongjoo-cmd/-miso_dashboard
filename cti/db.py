"""SQLite 스키마와 연결."""
from __future__ import annotations

import re
import secrets
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    extension TEXT,
    sync_dir  TEXT UNIQUE,      -- SYNC_ROOT 아래 최상위 폴더 이름(비어 있으면 name)
    active    INTEGER NOT NULL DEFAULT 1,
    hubspot_owner_id TEXT,      -- 허브스팟 딜 담당자 ID(딜 담당자 → 상담원 연결용)
    hire_date  TEXT,            -- 입사일 'YYYY-MM-DD' (근속·숙련도별 성과 비교용). 재입사자는 가장 최근 입사일
    leave_date TEXT,            -- 퇴사일 'YYYY-MM-DD'. 비어 있으면 재직 중이거나 퇴사일을 모름(employment_status 참고)
    team       TEXT,            -- Self | Cross | Retention | 관리자 | 교육
    role       TEXT,            -- Agent | SV | SEM | SOM | POM | Lead | Intern
    employment_status TEXT,     -- 재직 | 퇴사
    leave_basis TEXT            -- 퇴사일 근거: 입력 | 마지막 녹취로 추정 | 재입사 전날로 가정 | 미상
);

-- 상담원 입퇴사 이력(재입사하면 여러 줄). agents 의 hire_date·leave_date·team·role 은 가장 최근 줄이다
CREATE TABLE IF NOT EXISTS agent_stints (
    id          INTEGER PRIMARY KEY,
    agent_id    INTEGER NOT NULL REFERENCES agents(id),
    hire_date   TEXT NOT NULL,
    leave_date  TEXT,
    leave_basis TEXT,
    team        TEXT,
    role        TEXT,
    UNIQUE (agent_id, hire_date)
);

-- 아웃바운드 전용: 모든 통화는 에이전트가 고객에게 건 발신 통화다.
-- 녹취 파일 1개 = 통화 1건. 고객 전화번호 원문은 저장하지 않는다(개인정보 최소화).
CREATE TABLE IF NOT EXISTS calls (
    id               INTEGER PRIMARY KEY,
    agent_id         INTEGER NOT NULL REFERENCES agents(id),
    customer_key     TEXT,      -- 전화번호 HMAC(중복 제외 집계용, 복원 불가)
    customer_masked  TEXT,      -- 표시용 '010-****-5678'
    customer_phone   TEXT,      -- 전체 번호 '010-1234-5678'(관리자 화면에만 보임)
    started_at       TEXT NOT NULL,  -- 로컬 시각 'YYYY-MM-DD HH:MM:SS'
    duration_sec     INTEGER NOT NULL DEFAULT 0,
    duration_source  TEXT,      -- 'header' | 'size'
    source_key       TEXT UNIQUE,    -- '<에이전트 폴더>/<파일 경로>'의 HMAC (중복 적재 방지, 파일명에 번호가 있어 원문 미저장)
    file_bytes       INTEGER,
    drive_file_id    TEXT,            -- 구글 드라이브 파일 ID(재생용). 데모 녹취는 'demo'
    archived_at      TEXT,            -- 드라이브 '_백업' 폴더로 옮긴 시각(파일 ID는 그대로라 재생 가능)
    uploaded_at      TEXT,            -- 녹취 파일이 폴더에 올라온 시각(드라이브 생성 시각·폴더 파일 수정 시각, 로컬 시각)
    contracted       INTEGER NOT NULL DEFAULT 0  -- 에이전트 폴더 안 '계약완료' 폴더에 있는(있었던) 녹취
);
CREATE INDEX IF NOT EXISTS idx_calls_started ON calls(started_at);
CREATE INDEX IF NOT EXISTS idx_calls_agent_started ON calls(agent_id, started_at);
CREATE INDEX IF NOT EXISTS idx_calls_customer ON calls(customer_key);
CREATE INDEX IF NOT EXISTS idx_calls_drive ON calls(drive_file_id);

-- 휴대폰 통화 기록(SMS Backup & Restore 의 calls-*.xml). 안 받은 통화까지 전부 — 녹취의 정확한 통화시간을 여기서 채운다
CREATE TABLE IF NOT EXISTS call_log (
    id               INTEGER PRIMARY KEY,
    agent_id         INTEGER NOT NULL REFERENCES agents(id),
    customer_key     TEXT NOT NULL DEFAULT '',  -- 번호를 모르면 ''(NULL 이면 UNIQUE 가 중복을 못 막음)
    customer_masked  TEXT,
    customer_phone   TEXT,
    started_at       TEXT NOT NULL,  -- 로컬 시각(전화를 걸거나 받기 시작한 때)
    duration_sec     INTEGER NOT NULL DEFAULT 0,  -- 실제 통화한 시간(안 받으면 0)
    call_type        INTEGER,        -- 1 수신 · 2 발신 · 3 부재중 · 5 거절 …(안드로이드 값 그대로)
    UNIQUE (agent_id, started_at, customer_key)
);
CREATE INDEX IF NOT EXISTS idx_call_log_agent_started ON call_log(agent_id, started_at);
CREATE INDEX IF NOT EXISTS idx_call_log_customer ON call_log(customer_key, started_at);

-- 휴대폰 문자 기록(SMS Backup & Restore 의 sms-*.xml). 내용은 저장하지 않고 상대 번호·시각·방향만
CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY,
    agent_id         INTEGER NOT NULL REFERENCES agents(id),
    customer_key     TEXT NOT NULL DEFAULT '',
    customer_masked  TEXT,
    customer_phone   TEXT,
    sent_at          TEXT NOT NULL,  -- 로컬 시각
    box              INTEGER NOT NULL,  -- 1 받은 문자 · 2 보낸 문자
    kind             TEXT NOT NULL,     -- 'sms' | 'mms'
    UNIQUE (agent_id, sent_at, customer_key, box, kind)
);
CREATE INDEX IF NOT EXISTS idx_messages_agent_sent ON messages(agent_id, sent_at);
CREATE INDEX IF NOT EXISTS idx_messages_customer ON messages(customer_key, sent_at);

-- 허브스팟 777 파이프라인 '계약 완료' 딜의 연락처 번호(HMAC). 이 고객의 통화는 모두 '계약완료'로 보인다
CREATE TABLE IF NOT EXISTS hubspot_contracts (
    customer_key TEXT PRIMARY KEY,
    deal_id      TEXT,
    synced_at    TEXT
);

-- 허브스팟 계약 완료 딜의 계약 시각·담당자. 딜 1건에 연락처(번호)가 여러 개일 수 있어 (딜, 고객) 한 쌍이 한 행
CREATE TABLE IF NOT EXISTS hubspot_deals (
    deal_id       TEXT NOT NULL,
    customer_key  TEXT NOT NULL,
    contracted_at TEXT,          -- 계약 완료 단계가 된 시각(로컬). 허브스팟이 안 주면 NULL
    created_at    TEXT,          -- 딜 생성 시각
    close_date    TEXT,          -- 허브스팟 closedate(사람이 적는 종료일)
    modified_at   TEXT,          -- 딜 마지막 수정 시각
    stage_times   TEXT,          -- 단계별 진입 시각 JSON {"단계 이름": "YYYY-MM-DD HH:MM:SS", ...}
    owner_id      TEXT,          -- 허브스팟 딜 담당자 ID
    synced_at     TEXT,
    deal_source   TEXT,          -- 허브스팟 Lead Source 원문(예: Customer_Internet_Self)
    lead_type     TEXT,          -- deal_source 로 가른 유형: self | cross | retention | bb | manual
    lost_reason   TEXT,          -- 인터넷 Lost Reason (lost_reason_int_new). 유효 리드 판정용
    stage         TEXT,          -- 딜의 현재 단계 이름(예: 전화 시도, 상품 제안, Closed lost)
    PRIMARY KEY (deal_id, customer_key)
);
CREATE INDEX IF NOT EXISTS idx_hubspot_deals_customer ON hubspot_deals(customer_key);

-- 상담원이 통화하지 않은 시간(쉬는시간·식사·교육·후처리 업무 등). 근무시간·통화 가동률 계산용. 입력 경로는 아직 없음
CREATE TABLE IF NOT EXISTS breaks (
    id         INTEGER PRIMARY KEY,
    agent_id   INTEGER NOT NULL REFERENCES agents(id),
    started_at TEXT NOT NULL,   -- 로컬 시각
    ended_at   TEXT NOT NULL,
    kind       TEXT,            -- 휴식 | 식사 | 교육 | 후처리 | 기타
    UNIQUE (agent_id, started_at)
);
CREATE INDEX IF NOT EXISTS idx_breaks_agent_started ON breaks(agent_id, started_at);

-- 고객 한 명 = 한 행. 전화번호가 바뀌거나 번호가 둘이어도 같은 고객으로 묶는다. customer_id 는 번호와 상관없는 임의의 번호라 번호를 알 수 없다.
CREATE TABLE IF NOT EXISTS customers (
    customer_id        INTEGER PRIMARY KEY,   -- 앱이 직접 매긴다(MAX+1)
    hubspot_contact_id TEXT UNIQUE,           -- 허브스팟 연락처 ID. 번호가 바뀌어도 같은 연락처면 같은 고객
    created_at         TEXT NOT NULL
);
-- 고객이 쓴(쓰는) 전화번호 해시 → 고객. 번호 하나는 한 고객에만 속한다.
CREATE TABLE IF NOT EXISTS customer_phones (
    customer_key TEXT PRIMARY KEY,            -- customer_key(전화번호 HMAC)
    customer_id  INTEGER NOT NULL REFERENCES customers(customer_id),
    source       TEXT,                        -- seen(통화·문자에서 봄) | baekmega(휴대폰·연락처 함께 적힘) | hubspot(같은 연락처)
    first_seen   TEXT
);
CREATE INDEX IF NOT EXISTS idx_customer_phones_cid ON customer_phones(customer_id);

-- 후처리(통화 밖에서 하는 업무) 기록. 지금은 '문자'(보낸 문자)만 자동으로 채운다. 휴식·식사·교육 등은 breaks 에 있다.
-- link: 통화 끝나고 settings.after_work_window_min(기본 15분) 안에 같은 고객에게 보낸 문자는 '통화연계', 아니면 '단독'.
CREATE TABLE IF NOT EXISTS after_work (
    id              INTEGER PRIMARY KEY,
    agent_id        INTEGER NOT NULL REFERENCES agents(id),
    kind            TEXT NOT NULL,           -- 문자
    started_at      TEXT NOT NULL,           -- 문자를 보낸 시각
    customer_key    TEXT NOT NULL DEFAULT '',
    link            TEXT NOT NULL,           -- 통화연계 | 단독
    gap_sec         INTEGER,                 -- 직전 연결 통화가 끝난 뒤 몇 초 만에 보냈는지(24시간 안, 같은 상담원·고객). 없으면 NULL
    call_ended_at   TEXT,                    -- 그 통화가 끝난 시각
    UNIQUE (agent_id, kind, started_at, customer_key)
);
CREATE INDEX IF NOT EXISTS idx_after_work_agent ON after_work(agent_id, started_at);

-- 백메가 접수(주문) 1건 = 1행. speed_raw 시트는 한 달치만 남기니 매일 읽어 누적한다.
-- 주민번호·계좌·카드·주소 같은 개인정보 열은 가져오지 않는다. 전화번호는 HMAC 으로만 둔다.
CREATE TABLE IF NOT EXISTS install_status (
    order_ref        TEXT PRIMARY KEY,   -- 백메가 접수번호
    customer_key     TEXT NOT NULL DEFAULT '',  -- 휴대폰 번호 HMAC(없으면 연락처)
    alt_customer_key TEXT NOT NULL DEFAULT '',  -- 연락처 번호 HMAC(휴대폰과 다를 때)
    agent_id         INTEGER REFERENCES agents(id),  -- 담당자명이 상담원 이름과 같으면 연결, 아니면 NULL
    agent_name       TEXT,               -- 백메가 담당자명 그대로
    carrier          TEXT,
    product_type     TEXT,               -- 인터넷 | 모바일
    product          TEXT,
    status_raw       TEXT,               -- 백메가 진행상황 그대로
    status           TEXT NOT NULL,      -- 접수 | 진행중 | 설치완료 | 취소
    settle_status    TEXT,               -- 정산이전 | 정산대기 | 송금완료
    ordered_at       TEXT,               -- 접수일자
    registered_at    TEXT,               -- 등록일자
    opened_at        TEXT,               -- 개통일자(설치 완료)
    clawback_at      TEXT,               -- 환수일자
    settled_at       TEXT,               -- 정산일자
    paid_at          TEXT,               -- 송금일자
    first_seen       TEXT NOT NULL,      -- 우리 DB 가 처음 본 시각
    last_seen        TEXT NOT NULL       -- 가장 최근 읽은 시각
);
CREATE INDEX IF NOT EXISTS idx_install_customer ON install_status(customer_key);
CREATE INDEX IF NOT EXISTS idx_install_alt_customer ON install_status(alt_customer_key);
CREATE INDEX IF NOT EXISTS idx_install_agent ON install_status(agent_id, ordered_at);

-- 접수 상태가 바뀔 때마다 한 줄(시트는 덮어써지니 변화를 남겨 둔다). seen_at = 우리가 변화를 본 시각
CREATE TABLE IF NOT EXISTS install_status_history (
    id         INTEGER PRIMARY KEY,
    order_ref  TEXT NOT NULL,
    status_raw TEXT,
    status     TEXT NOT NULL,
    seen_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_install_hist_order ON install_status_history(order_ref, seen_at);

-- 백메가 접수(주문) 1건당 1행: 담당 상담원 · 접수까지의 통화·문자 · 리드타임. 접수일시를 계약 시점으로 본다(2026-11-30 결정).
CREATE TABLE IF NOT EXISTS order_funnel (
    order_ref         TEXT PRIMARY KEY,   -- install_status.order_ref
    customer_key      TEXT NOT NULL DEFAULT '',
    agent_id          INTEGER REFERENCES agents(id),  -- 백메가 담당자(성과를 인정하는 상담원)
    status            TEXT NOT NULL,      -- install_status.status
    ordered_at        TEXT NOT NULL,      -- 접수일시(계약 시점)
    opened_at         TEXT,               -- 개통일시
    first_call_at     TEXT,               -- 접수 전 첫 연결 통화
    calls_before      INTEGER NOT NULL DEFAULT 0,  -- 접수 전 연결 통화 수(녹취 기준, 통화시간 > 0)
    talk_sec_before   INTEGER NOT NULL DEFAULT 0,  -- 그 통화시간 합
    sms_sent_before   INTEGER NOT NULL DEFAULT 0,  -- 접수 전 보낸 문자 수
    attempts_logged   INTEGER,            -- 접수 전 발신 시도(안 받은 것 포함, 콜로그 기준). 담당자의 콜로그가 없으면 NULL
    agents_involved   INTEGER NOT NULL DEFAULT 0,  -- 접수 전에 이 고객과 통화·문자한 상담원 수
    last_touch_agent_id INTEGER REFERENCES agents(id),  -- 접수 직전 마지막 접촉(연결 통화·보낸 문자)한 상담원
    last_touch_at     TEXT,
    last_touch_basis  TEXT,               -- call | sms
    agent_matches     INTEGER,            -- 담당자 = 마지막 접촉자면 1, 아니면 0, 접촉 없으면 NULL
    days_first_call_to_order REAL,        -- 첫 통화 → 접수(일)
    days_order_to_open       REAL,        -- 접수 → 개통(일)
    deal_id           TEXT,               -- 연결된 허브스팟 딜(같은 고객의 딜 중 접수 전에 만들어진 가장 최근 것). 없으면 NULL
    deal_source       TEXT,               -- 그 딜의 Lead Source
    lead_type         TEXT,               -- self | cross | retention | bb | manual. 딜을 못 찾으면 NULL
    computed_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_funnel_agent ON order_funnel(agent_id, ordered_at);
CREATE INDEX IF NOT EXISTS idx_order_funnel_customer ON order_funnel(customer_key);

-- 계약 딜을 어느 상담원 성과로 볼지(딜 1건당 1행). 계약일 이전 마지막 접촉(연결 통화·보낸 문자)한 상담원
CREATE TABLE IF NOT EXISTS deal_attribution (
    deal_id       TEXT PRIMARY KEY,
    customer_key  TEXT NOT NULL,
    contracted_at TEXT NOT NULL,            -- 딜 계약 완료 시각(로컬)
    agent_id      INTEGER REFERENCES agents(id),  -- 귀속된 상담원(접촉이 하나도 없으면 NULL)
    basis         TEXT NOT NULL,            -- call | sms | deal_owner | none
    touched_at    TEXT,                     -- 귀속 근거가 된 마지막 접촉 시각
    gap_days      REAL,                     -- 마지막 접촉 → 계약일 간격(일). 나중에 기간 필터용
    installed_at  TEXT,                     -- install_status 에서 설치완료가 된 시각
    computed_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_deal_attr_agent ON deal_attribution(agent_id, contracted_at);
CREATE INDEX IF NOT EXISTS idx_deal_attr_customer ON deal_attribution(customer_key);

-- 이미 읽은 통화 기록·문자 백업 파일(드라이브 파일 ID)
CREATE TABLE IF NOT EXISTS call_log_files (
    file_id   TEXT PRIMARY KEY,
    agent_id  INTEGER NOT NULL REFERENCES agents(id),
    read_at   TEXT NOT NULL,
    entries   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'viewer'))
);

-- 회원가입 인증번호(슬랙 DM). 번호는 해시로만 둔다.
CREATE TABLE IF NOT EXISTS signup_codes (
    email      TEXT PRIMARY KEY,
    code_hash  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    tries      INTEGER NOT NULL DEFAULT 0,
    sent_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    expires_at TEXT NOT NULL
);

-- 드라이브 백업 요청: 대시보드가 쌓고, Apps Script 가 가져가 처리한 뒤 결과를 알려 준다
CREATE TABLE IF NOT EXISTS drive_tasks (
    id           INTEGER PRIMARY KEY,
    agent_id     INTEGER NOT NULL REFERENCES agents(id),
    requested_by TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending',  -- pending | done | failed
    done_at      TEXT,
    moved        INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    message      TEXT
);

CREATE TABLE IF NOT EXISTS backups (
    id           INTEGER PRIMARY KEY,
    agent_id     INTEGER NOT NULL REFERENCES agents(id),
    created_at   TEXT NOT NULL,
    archive_path TEXT NOT NULL,
    file_count   INTEGER NOT NULL,
    total_bytes  INTEGER NOT NULL,
    performed_by TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "min_call_sec": "10",
    # 헤더에서 길이를 못 읽는 형식은 '파일 크기 / 비트레이트'로 통화시간을 추정한다.
    "fallback_kbps": "128",
    # 통화 끝나고 이 분 안에 같은 고객에게 보낸 문자는 '통화연계 후처리'(2026-11-30 결정; 문자가 나가는 시간 분포에서 증가가 꺾이는 지점)
    "after_work_window_min": "15",
}


class Row(dict):
    """이름(row["id"])과 순서(row[0]) 둘 다로 꺼낼 수 있는 행 — sqlite3.Row 와 같은 사용법."""
    __slots__ = ("_values",)

    def __init__(self, keys, values):
        super().__init__(zip(keys, values))
        self._values = values

    def __getitem__(self, k):
        return self._values[k] if isinstance(k, int) else dict.__getitem__(self, k)


def _pg_sql(sql: str) -> str:
    """SQLite 문법을 Postgres 로: ? → %s, INSERT OR IGNORE → ON CONFLICT DO NOTHING."""
    sql = sql.replace("%", "%%").replace("?", "%s")
    if re.match(r"\s*INSERT OR IGNORE", sql, re.I):
        sql = re.sub(r"INSERT OR IGNORE", "INSERT", sql, count=1, flags=re.I).rstrip().rstrip(";")
        sql += " ON CONFLICT DO NOTHING"
    return sql


class PgConnection:
    """psycopg 연결을 sqlite3.Connection 처럼 쓰게 하는 얇은 래퍼."""
    is_pg = True

    def __init__(self, url: str):
        import psycopg
        from psycopg.types.numeric import FloatLoader

        def row_factory(cursor):
            keys = [d.name for d in cursor.description] if cursor.description else []
            return lambda values: Row(keys, values)

        self._c = psycopg.connect(url, row_factory=row_factory, prepare_threshold=None)
        self._c.adapters.register_loader("numeric", FloatLoader)  # AVG() 결과를 float 로

    def execute(self, sql: str, params=()):
        return self._c.execute(_pg_sql(sql), tuple(params) or None)

    def executemany(self, sql: str, seq):
        with self._c.cursor() as cur:
            cur.executemany(_pg_sql(sql), list(seq))

    def executescript(self, script: str):
        self._c.execute(script)

    def commit(self):
        self._c.commit()

    def rollback(self):
        self._c.rollback()

    def close(self):
        self._c.close()


def _pg_schema() -> str:
    return re.sub(r"(\bid\s+)INTEGER PRIMARY KEY", r"\1BIGSERIAL PRIMARY KEY", SCHEMA)


_pg_ready: set[str] = set()
_pg_ready_lock = threading.Lock()


def is_url(target) -> bool:
    return isinstance(target, str) and target.startswith(("postgres://", "postgresql://"))


def connect(target):
    """target 이 postgres:// URL 이면 Postgres(Vercel 등), 아니면 SQLite 파일 경로."""
    if is_url(target):
        conn = PgConnection(target)
        with _pg_ready_lock:
            if target not in _pg_ready:
                _init(conn, _pg_schema())
                _pg_ready.add(target)
        return conn
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    _init(conn, SCHEMA)
    return conn


# 이미 만들어진 DB에 나중에 추가된 열: (테이블, 열, 타입)
_ADDED_COLUMNS = [("calls", "drive_file_id", "TEXT"), ("calls", "archived_at", "TEXT"),
                  ("calls", "uploaded_at", "TEXT"), ("calls", "contracted", "INTEGER NOT NULL DEFAULT 0"),
                  ("calls", "customer_phone", "TEXT"), ("agents", "hubspot_owner_id", "TEXT"),
                  ("agents", "hire_date", "TEXT"), ("agents", "leave_date", "TEXT"), ("agents", "team", "TEXT"),
                  ("agents", "role", "TEXT"), ("agents", "employment_status", "TEXT"), ("agents", "leave_basis", "TEXT"),
                  ("hubspot_deals", "deal_source", "TEXT"), ("hubspot_deals", "lead_type", "TEXT"),
                  ("hubspot_deals", "lost_reason", "TEXT"), ("hubspot_deals", "stage", "TEXT"),
                  ("order_funnel", "deal_id", "TEXT"), ("order_funnel", "deal_source", "TEXT"), ("order_funnel", "lead_type", "TEXT")]


def _migrate(conn) -> None:
    for table, col, typ in _ADDED_COLUMNS:
        if getattr(conn, "is_pg", False):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {typ}")
        elif col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def _init(conn, schema: str) -> None:
    # 인덱스가 새 열을 참조할 수 있으므로 테이블 생성 → 열 추가 → 나머지 순서로
    tables, rest = _split_schema(schema)
    conn.executescript(tables)
    _migrate(conn)
    conn.executescript(rest)
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    # 전화번호 해시용 비밀키 — DB마다 한 번 생성. API로 노출하지 않는다.
    conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES ('customer_hash_key', ?)",
                 (secrets.token_hex(32),))
    conn.commit()


def _split_schema(schema: str) -> tuple[str, str]:
    stmts = [s.strip() for s in schema.split(";") if s.strip()]
    tables = [s for s in stmts if s.upper().lstrip().startswith(("CREATE TABLE", "--"))
              and "CREATE TABLE" in s.upper()]
    rest = [s for s in stmts if s not in tables]
    return ";\n".join(tables) + ";", (";\n".join(rest) + ";") if rest else ""


def insert_returning_id(conn, sql: str, params=()) -> int:
    if getattr(conn, "is_pg", False):
        return conn.execute(sql.rstrip().rstrip(";") + " RETURNING id", params).fetchone()[0]
    return conn.execute(sql, params).lastrowid


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else DEFAULT_SETTINGS.get(key)


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def get_setting_int(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return int(row["value"] if row else DEFAULT_SETTINGS[key])
