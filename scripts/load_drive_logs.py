"""이 Mac 에 동기화된 드라이브('계약완료 녹취 문자 백업')의 통화 기록·문자·녹취를 DB 에 적재한다.
Apps Script 가 하던 일을 같은 함수(calllog.ingest_file·ingest_messages, ingest.ingest_records)로 직접 한다.

    python -m scripts.load_drive_logs [--only calls,sms,rec] [--agents 홍길동,김철수] [--sync-root <폴더>]

- calls : <에이전트>/<에이전트>_콜로그/calls-*.xml. 파일 하나가 최근 2000건짜리 전체 백업이라 모두 읽을 필요 없다.
          가장 최근 파일부터 시작해, 그 파일의 가장 오래된 통화 시각 이후에 만들어진 파일 중 가장 오래된 것으로 건너뛰며
          겹치게 이어 읽는다. 이미 읽은 파일이나 DB 에 있는 마지막 통화 시각에 닿으면 멈춘다(매일 돌려도 몇 개만 읽음).
- sms   : sms-*.xml 은 첨부 포함 전체 백업(150MB 안팎)이라 가장 최근 파일 하나만 훑는다. 번호·시각·방향만 저장(내용은 안 읽음).
- rec   : 녹취 파일은 열지 않고 이름·크기만 본다(드라이브 다운로드 방지). 통화시간은 콜로그로 채운다.
상담원 = agents 표에 sync_dir 가 있는 폴더(scripts.build_agent_master 로 만듦). DB 는 DATABASE_URL → CTI_DB → data/cti.db.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cti import afterwork, attribution, calllog, customers, ingest  # noqa: E402
from cti.baekmega import nfc  # noqa: E402
from cti.db import connect  # noqa: E402

DEFAULT_ROOT = os.environ.get("CTI_DRIVE_ROOT", "")   # 동기화된 드라이브 폴더. data/pipeline.env 에 적어 둔다(저장소에 안 올라감)
CALL_TAG = re.compile(r"<call\s([^>]*?)/?>")
SMS_TAG = re.compile(r"<(sms|mms)\s([^>]*?)/?>")
ATTR = re.compile(r'([\w:-]+)="([^"]*)"')
STAMP = re.compile(r"^(calls|sms)-(\d{14})\.xml$")
CHUNK = 16 * 1024 * 1024
TAIL = 8192           # 청크 경계에서 잘린 태그를 잇기 위해 남기는 끝부분
FLUSH = 20000


def attrs(text: str) -> dict:
    return dict(ATTR.findall(text))


def parse_calls(text: str) -> list[list]:
    """calls-*.xml 글자 → [[번호, 시작 epoch ms, 통화초, 유형], ...]"""
    out = []
    for m in CALL_TAG.finditer(text):
        a = attrs(m.group(1))
        if "date" in a and "number" in a:
            out.append([a["number"], a["date"], a.get("duration", "0"), a.get("type", "0")])
    return out


def scan_messages(fh, chunk: int = CHUNK):
    """sms-*.xml 을 조각으로 읽으며 [[상대 번호, 시각 ms, 1 받음·2 보냄, 'sms'|'mms'], ...] 를 차례로 내보낸다.
    첨부(base64)는 정규식으로 여는 태그만 보므로 읽어도 파싱하지 않는다."""
    buf, base, done_to = "", 0, 0   # base: buf[0]의 전체 글자 위치, done_to: 여기까지는 이미 처리함
    while True:
        data = fh.read(chunk)
        if not data:
            break
        buf += data
        last_end = done_to
        for m in SMS_TAG.finditer(buf):
            if base + m.end() <= done_to:
                continue
            a = attrs(m.group(2))
            kind = m.group(1)
            box = a.get("type") if kind == "sms" else a.get("msg_box")
            addr = a.get("address", "")
            if box in ("1", "2") and a.get("date") and addr:
                yield [addr.split("~")[0].split(",")[0], a["date"], int(box), kind]
            last_end = max(last_end, base + m.end())
        done_to = last_end
        keep = min(len(buf), TAIL)
        base += len(buf) - keep
        buf = buf[-keep:] if keep else ""


def stamped(folder: Path, prefix: str) -> list[tuple[datetime, str]]:
    out = []
    for n in os.listdir(folder):
        m = STAMP.match(n)
        if m and m.group(1) == prefix:
            out.append((datetime.strptime(m.group(2), "%Y%m%d%H%M%S"), n))
    return sorted(out)


def _min_dt(entries: list[list]) -> datetime | None:
    try:
        return min(calllog._local(e[1]) for e in entries)
    except (ValueError, TypeError):
        return None


def load_calls(conn, agent: str, logdir: Path, max_files: int = 200, deep: bool = False) -> dict:
    files = stamped(logdir, "calls")
    res = {"files": 0, "added": 0, "filled": 0}
    if not files:
        return res
    row = conn.execute("SELECT MAX(started_at) FROM call_log WHERE agent_id = "
                       "(SELECT id FROM agents WHERE sync_dir = ?)", (agent,)).fetchone()
    known_latest = None if deep else (row[0] if row and row[0] else None)   # deep: 이미 있는 기간과 겹쳐도 끝까지 이어 읽기
    done_ids = set(calllog.known_files(conn, [f"{agent}/{n}" for _, n in files]))
    ts, name = files[-1]
    read_min = None
    for _ in range(max_files):
        fid = f"{agent}/{name}"
        if fid in done_ids and res["files"] > 0 and not deep:
            break                       # 앞서 읽은 파일에 닿음 → 그 이전은 이미 채워짐
        entries = parse_calls((logdir / name).read_text(encoding="utf-8", errors="replace"))
        r = calllog.ingest_file(conn, fid, agent, entries)
        res["files"] += 1
        res["added"] += r["added"]
        res["filled"] += r["filled"]
        mn = _min_dt(entries)
        if mn is None or (read_min is not None and mn >= read_min):
            break                       # 더 오래된 통화가 안 나옴
        read_min = mn
        if known_latest and mn.strftime("%Y-%m-%d %H:%M:%S") <= known_latest:
            break                       # DB 의 마지막 통화와 겹침
        older = [(t, n) for t, n in files if t >= mn and n != name and (t, n) < (ts, name)]
        if not older:
            break
        ts, name = older[0]             # mn 이후에 만들어진 파일 중 가장 오래된 것(겹침 보장)
    return res


def is_complete(path: Path) -> bool:
    """업로드가 중간에 끊긴 파일은 끝이 닫히지 않는다 — 문자 백업 XML 은 마지막이 </smses> 여야 완전하다."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(fh.tell() - 256, 0))
            return b"</smses>" in fh.read()
    except OSError:
        return False


def load_sms(conn, agent: str, logdir: Path) -> dict:
    """가장 최근의 '완전한' 문자 백업 하나만 읽는다(전체 백업이라 이력이 다 들어 있다). 끊긴 파일은 건너뛴다."""
    files = stamped(logdir, "sms")
    name = next((n for _, n in reversed(files) if is_complete(logdir / n)), None)
    if name is None:
        return {"read": False, "added": 0, "incomplete": bool(files)}
    skipped = files[-1][1] != name   # 더 최신 파일이 있었지만 불완전해서 건너뜀
    fid = f"{agent}/{name}"
    if calllog.known_files(conn, [fid]):
        return {"read": False, "added": 0, "incomplete": skipped}
    added, batch = 0, []
    with open(logdir / name, encoding="utf-8", errors="replace") as fh:
        for e in scan_messages(fh):
            batch.append(e)
            if len(batch) >= FLUSH:
                added += calllog.ingest_messages(conn, fid, agent, batch, done=False)["added"]
                batch = []
    added += calllog.ingest_messages(conn, fid, agent, batch, done=True)["added"]
    return {"read": True, "added": added, "incomplete": skipped}


def recordings(root: Path, agent_dir: str, skip: str):
    """에이전트 폴더 아래 녹취 파일의 (상대경로, 이름, 크기, 계약완료 폴더 여부). 파일은 열지 않는다."""
    base = root / agent_dir
    stack = [(base, False)]
    while stack:
        d, contract = stack.pop()
        with os.scandir(d) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name != skip:
                        stack.append((Path(e.path), contract or nfc(e.name) == "계약완료"))
                elif e.is_file():
                    yield os.path.relpath(e.path, root), e.name, e.stat().st_size, contract


def load_recordings(conn, root: Path, agent: str, first: bool, batch_size: int = 2000) -> dict:
    total = {"added": 0, "already": 0}
    batch = []
    skip = next((n for n in os.listdir(root / agent) if n.endswith("콜로그") or "콜로그" in nfc(n)), "")

    def flush(is_first):
        r = ingest.ingest_records(conn, batch, first=is_first)
        total["added"] += r["added"]
        total["already"] += r["already"]

    for rel, name, size, contract in recordings(root, agent, skip):
        # 같은 통화가 메인·보관용 드라이브, 계약완료 폴더 안팎에 흩어져 있어도 한 건이 되게 폴더 경로 없이 에이전트+파일 이름으로 구분
        batch.append({"id": f"local:{nfc(agent)}/{nfc(name)}", "agent": agent, "name": name, "size": size,
                      "contract": contract})
        if len(batch) >= batch_size:
            flush(first)
            first, batch = False, []
    if batch:
        flush(first)
    return total


def allow_dataless_reads() -> None:
    """맥의 백그라운드(launchd) 작업은 드라이브에서 아직 내려받지 않은 파일을 읽으면 'Resource deadlock avoided' 오류가 난다.
    이 프로세스에서는 읽을 때 파일을 내려받도록 허용한다(macOS 가 아니면 아무 일도 안 한다)."""
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        # IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES=3, IOPOL_SCOPE_PROCESS=0, IOPOL_MATERIALIZE_DATALESS_FILES_ON=2
        ctypes.CDLL("libc.dylib", use_errno=True).setiopolicy_np(3, 0, 2)
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    allow_dataless_reads()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sync-root", default=DEFAULT_ROOT)
    ap.add_argument("--only", default="calls,sms,rec")
    ap.add_argument("--deep", action="store_true", help="보관용 드라이브처럼 이미 최근 기록이 있어도 오래된 콜로그까지 끝까지 읽기")
    ap.add_argument("--agents", default="", help="쉼표로 구분한 상담원 이름(기본: sync_dir 가 있는 전부)")
    a = ap.parse_args()
    if not a.sync_root:
        print("드라이브 폴더 경로가 없어요. --sync-root 로 주거나 환경 변수 CTI_DRIVE_ROOT 를 정하세요.")
        return 2
    root, only = Path(a.sync_root), set(a.only.split(","))
    target = os.environ.get("DATABASE_URL") or os.environ.get("CTI_DB") or str(
        Path(__file__).resolve().parent.parent / "data" / "cti.db")
    conn = connect(target)
    want = {nfc(x.strip()) for x in a.agents.split(",") if x.strip()}
    dirs = [r["sync_dir"] for r in conn.execute("SELECT sync_dir FROM agents WHERE sync_dir IS NOT NULL").fetchall()]
    dirs = sorted(d for d in dirs if (root / d).is_dir() and (not want or nfc(d) in want))
    print(f"상담원 폴더 {len(dirs)}개 · 작업 {','.join(sorted(only))}")
    first, failed = True, []
    for agent in dirs:
        t0, line = time.time(), [f"{nfc(agent):<6}"]
        try:
            logdir = next((root / agent / n for n in os.listdir(root / agent) if "콜로그" in nfc(n)), None)
            if "calls" in only and logdir:
                r = load_calls(conn, agent, logdir, deep=a.deep)
                line.append(f"콜로그 {r['files']}파일 +{r['added']}건(통화시간 {r['filled']}건 채움)")
            if "sms" in only and logdir:
                r = load_sms(conn, agent, logdir)
                line.append((f"문자 +{r['added']}건" if r["read"] else "문자 건너뜀")
                            + (" (최신 파일이 불완전해 이전 파일 사용)" if r.get("incomplete") else ""))
            if "rec" in only:
                r = load_recordings(conn, root, agent, first)
                first = False
                line.append(f"녹취 +{r['added']}건(기존 {r['already']})")
        except OSError as e:           # 한 상담원의 파일을 못 읽어도 나머지는 계속한다
            failed.append(nfc(agent))
            line.append(f"[읽지 못함] {e}")
        print(" · ".join(line), f"[{time.time() - t0:.0f}초]", flush=True)
    customers.rebuild(conn)             # 새 번호를 고객으로
    attribution.recompute(conn)
    attribution.recompute_orders(conn)  # 새 통화·문자가 들어왔으니 접수별 퍼널 갱신
    afterwork.recompute(conn)           # 후처리(문자) 분류 갱신
    conn.close()
    if failed:
        print(f"[주의] 파일을 읽지 못한 상담원 {len(failed)}명: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
