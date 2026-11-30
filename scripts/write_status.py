"""일일 적재의 단계별 결과를 웹 도구가 우측 상단에 보여 줄 status.json 으로 만든다.

    python -m scripts.write_status <단계 폴더> <데이터 기준일(어제)> <내보낼 json 경로>

단계 폴더에는 단계마다 NN.name · NN.rc(종료 코드) · NN.out(출력) · NN.sec(걸린 초)가 있다(scripts/daily_pipeline.sh 가 만든다).
실패 사유는 출력의 마지막 오류 줄을 쓰되, 웹에 올라가므로 전화번호·이메일·내 컴퓨터 경로는 가린다.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

PHONE = re.compile(r"(?<!\d)(?:\+?82[-\s.]?)?0?\d{1,2}[-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)")
LONGNUM = re.compile(r"\d{7,}")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PATH = re.compile(r"(?:/Users/[^\s'\"]+|/private/[^\s'\"]+|/var/[^\s'\"]+|~/[^\s'\"]+|[A-Za-z]:\\[^\s'\"]+)")
ERROR_LINE = re.compile(r"(Error|Exception|오류|실패|중단|주의|읽지 못|denied|Errno|Traceback)", re.I)


def sanitize(text: str, limit: int = 160) -> str:
    t = EMAIL.sub("<이메일>", text)
    t = PATH.sub("<경로>", t)
    t = PHONE.sub("<번호>", t)
    t = LONGNUM.sub("<숫자>", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= limit else t[: limit - 1] + "…"


def reason_from_output(output: str, rc: int) -> str:
    lines = [l.strip() for l in output.splitlines() if l.strip() and not l.strip().startswith("File ")]
    hit = next((l for l in reversed(lines) if ERROR_LINE.search(l) and not l.startswith("Traceback")), None)
    pick = hit or (lines[-1] if lines else "")
    return sanitize(pick) or f"종료 코드 {rc} (출력 없음)"


def build(stepdir: Path, data_through: str, now: datetime | None = None, last_ok_at: str | None = None) -> dict:
    now = now or datetime.now()
    steps = []
    for name_file in sorted(stepdir.glob("*.name")):
        k = name_file.stem
        rc = int((stepdir / f"{k}.rc").read_text().strip() or 1) if (stepdir / f"{k}.rc").exists() else 1
        out = (stepdir / f"{k}.out").read_text(encoding="utf-8", errors="replace") if (stepdir / f"{k}.out").exists() else ""
        sec = int((stepdir / f"{k}.sec").read_text().strip() or 0) if (stepdir / f"{k}.sec").exists() else 0
        step = {"name": name_file.read_text(encoding="utf-8").strip(), "ok": rc == 0, "seconds": sec}
        if rc != 0:
            step["reason"] = reason_from_output(out, rc)
        steps.append(step)
    failed = [s for s in steps if not s["ok"]]
    ran_at = now.strftime("%Y-%m-%d %H:%M:%S")
    return {"ran_at": ran_at, "last_ok_at": ran_at if not failed else last_ok_at, "data_through": data_through, "ok": not failed,
            "failed": [{"name": s["name"], "reason": s["reason"]} for s in failed], "steps": steps}


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__)
        return 2
    out = Path(argv[3])
    try:                                   # 이번에 실패하면 지난 성공 시각을 이어서 보여 준다
        prev = json.loads(out.read_text(encoding="utf-8")).get("last_ok_at")
    except (OSError, ValueError):
        prev = None
    data = build(Path(argv[1]), argv[2], last_ok_at=prev)
    Path(argv[3]).parent.mkdir(parents=True, exist_ok=True)
    Path(argv[3]).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"상태 기록: {'성공' if data['ok'] else '실패 ' + ', '.join(f['name'] for f in data['failed'])} → {argv[3]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
