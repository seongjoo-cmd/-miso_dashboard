#!/bin/bash
# 30분마다 (launchd com.miso.analytics-uploads): 관리 메뉴의 업로드 현황만 다시 계산해 웹에 올린다.
#   폴더에 올라온 콜로그·문자 파일을 다시 읽는 것뿐이라 가볍다. 녹취·허브스팟·접수 적재와 공유 데이터는 건드리지 않는다(그건 매일 08:00).
#   일일 적재가 돌고 있으면 그냥 건너뛴다. 로그: data/logs/uploads_<오늘>.log
export PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin HOME=/Users/miso PYTHONIOENCODING=utf-8
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$HOME/.cache/miso-analytics-venv/bin/python}"
export CTI_DB="$ROOT/data/real.db"
[ -f "$ROOT/data/pipeline.env" ] && set -a && . "$ROOT/data/pipeline.env" && set +a
LOG="$ROOT/data/logs/uploads_$(date +%F).log"; mkdir -p "$ROOT/data/logs"
LOCK="$ROOT/data/.uploads.lock"
if pgrep -f "scripts/daily_pipeline.sh" >/dev/null; then echo "[$(date +%T)] 일일 적재 중이라 건너뜀" >> "$LOG"; exit 0; fi
mkdir "$LOCK" 2>/dev/null || { echo "[$(date +%T)] 이전 갱신이 아직 돌고 있어 건너뜀" >> "$LOG"; exit 0; }
trap 'rmdir "$LOCK"' EXIT
cd "$ROOT" || exit 1
{
  echo "[$(date +%T)] 업로드 현황 갱신"
  "$PY" -W ignore -m scripts.upload_health || { echo "✗ 점검 실패"; exit 1; }
  PROJECT="${CF_PAGES_PROJECT:-miso-analytics}"
  (cd "$ROOT/deploy" && "$ROOT/deploy/node_modules/.bin/wrangler" pages deploy --project-name "$PROJECT" --commit-dirty=true 2>&1 | tail -2)
  echo "[$(date +%T)] 끝"
} >> "$LOG" 2>&1
