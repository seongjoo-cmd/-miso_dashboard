#!/bin/bash
# 매일 백메가 접수 리스트를 data/real.db 에 누적 적재 (launchd com.miso.baekmega-load, 12:00)
# benefit-sheet 의 com.miso.raw(11:20)가 내려받아 둔 가장 최근 엑셀을 읽는다. 같은 파일을 다시 읽어도 결과는 같다(접수번호 단위로 갈아 끼움).
export PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin HOME=/Users/miso PYTHONIOENCODING=utf-8
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DL=/Users/miso/miso-automation/benefit-sheet/downloads
PY=/Users/miso/miso-automation/.venv/bin/python
mkdir -p "$ROOT/data/logs"
LOG="$ROOT/data/logs/baekmega_$(date +%F).log"
{
  echo "===== $(date '+%F %T') ====="
  F=$(ls -t "$DL"/raw_*.xlsx 2>/dev/null | head -1)
  if [ -z "$F" ]; then echo "[중단] 엑셀이 없어요: $DL"; exit 1; fi
  echo "파일: $(basename "$F") ($(stat -f '%Sm' -t '%F %T' "$F"))"
  cd "$ROOT" && CTI_DB="$ROOT/data/real.db" "$PY" -W ignore -m scripts.load_baekmega "$F"
} >> "$LOG" 2>&1
RC=$?
find "$ROOT/data/logs" -name 'baekmega_*.log' -mtime +30 -delete
exit $RC
