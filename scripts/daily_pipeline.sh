#!/bin/bash
# 매일 08:00 (launchd com.miso.analytics-daily): 어제까지의 데이터를 적재하고, 공유용 데이터를 만들어 웹 도구에 올린다.
#   1) 백메가 접수 적재  2) 드라이브 통화·문자·녹취 적재(고객 ID·후처리·접수별 퍼널 재계산 포함)
#   3) 개인정보 뺀 공유용 DB → Parquet → Cloudflare 배포  4) 그날 기준 복사본을 data/snapshots/<어제 날짜>/ 에 보관(14일)
# 한 단계가 실패해도 나머지는 계속하고, 끝에 실패한 단계를 알려 준다. 로그: data/logs/daily_<오늘>.log
export PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin HOME=/Users/miso PYTHONIOENCODING=utf-8
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$HOME/.cache/miso-analytics-venv/bin/python}"
export CTI_DB="$ROOT/data/real.db"
# 내 컴퓨터에만 있는 설정(드라이브 폴더 경로 등). 저장소에는 올라가지 않는다: data/pipeline.env 에  CTI_DRIVE_ROOT="…"
[ -f "$ROOT/data/pipeline.env" ] && set -a && . "$ROOT/data/pipeline.env" && set +a
LOGDIR="$ROOT/data/logs"; mkdir -p "$LOGDIR"
TODAY="$(date +%F)"; YDAY="$(date -v-1d +%F)"
LOG="$LOGDIR/daily_$TODAY.log"
FAILED=()
step() { local name="$1"; shift; echo "[$(date +%T)] ▶ $name"; "$@"; local rc=$?
  if [ $rc -eq 0 ]; then echo "[$(date +%T)] ✓ $name"; else echo "[$(date +%T)] ✗ $name (종료코드 $rc)"; FAILED+=("$name"); fi; }
snapshot() {
  local d="$ROOT/data/snapshots/$YDAY"; mkdir -p "$d" && cp "$ROOT"/site/data/*.parquet "$ROOT"/site/data/manifest.json "$d"/ \
    && echo "복사본: $d ($(du -sh "$d" | cut -f1))"
  find "$ROOT/data/snapshots" -mindepth 1 -maxdepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null
}
{
  echo "===== $(date '+%F %T') 일일 적재 (기준일: 어제 $YDAY) ====="
  cd "$ROOT" || exit 1
  step "백메가 접수 적재" bash "$ROOT/scripts/daily_baekmega.sh"
  step "드라이브 통화·문자·녹취 적재" caffeinate -i "$PY" -W ignore -m scripts.load_drive_logs
  step "공유 데이터 만들기·웹 배포" env PY="$PY" caffeinate -i bash "$ROOT/scripts/publish_site.sh"
  step "날짜별 복사본 보관" snapshot
  if [ ${#FAILED[@]} -gt 0 ]; then
    echo "===== 실패한 단계: ${FAILED[*]} ====="
    osascript -e "display notification \"실패: ${FAILED[*]}\" with title \"미소 분석 일일 적재\"" 2>/dev/null
  else
    echo "===== 모두 성공 ====="
  fi
  date '+%F %T' > "$LOGDIR/daily_$TODAY.done"
} >> "$LOG" 2>&1
find "$LOGDIR" -name 'daily_*.log' -mtime +30 -delete; find "$LOGDIR" -name 'daily_*.done' -mtime +30 -delete
