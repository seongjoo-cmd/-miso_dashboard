#!/bin/bash
# 공유용 DB → Parquet → Cloudflare Pages 배포. 매일 launchd 에서 돌리거나 손으로 실행한다.
#   준비: wrangler 로그인(배포할 Cloudflare 계정) · pip install duckdb · Pages 프로젝트 이름은 CF_PAGES_PROJECT 로
#   로그인: 사이트 자체 로그인(허용 이메일 두 명). 비밀번호는 deploy/tools/set-password.mjs 로 정한다.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PY="${PY:-python3}"
PROJECT="${CF_PAGES_PROJECT:-miso-analytics}"
"$PY" -m scripts.export_shared_db          # 개인정보를 빼고, 남았는지 검사(남으면 여기서 멈춤)
"$PY" -m scripts.export_parquet
# 로그인 서명 비밀값: 없으면 한 번만 무작위로 만들어 Cloudflare 비밀 설정에 넣는다(화면에 출력하지 않는다)
W="$ROOT/deploy/node_modules/.bin/wrangler"
if ! (cd "$ROOT/deploy" && "$W" pages secret list --project-name "$PROJECT" 2>/dev/null | grep -q SESSION_SECRET); then
  (cd "$ROOT/deploy" && openssl rand -base64 48 | tr -d '\n' | "$W" pages secret put SESSION_SECRET --project-name "$PROJECT" >/dev/null) && echo "로그인 서명 비밀값(SESSION_SECRET)을 만들었어요."
fi
(cd "$ROOT/deploy" && "$W" pages deploy --project-name "$PROJECT" --commit-dirty=true)   # deploy/wrangler.toml 이 ../site 를 올리고, deploy/functions 가 접근을 막는다
