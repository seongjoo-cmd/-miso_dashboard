# 미소 분석 (정적 웹 도구)

브라우저에서 DuckDB 로 SQL 을 돌리는 분석 화면이에요. 데이터는 `data/*.parquet` 파일이고, Cloudflare Pages 에 올려 두 사람이 함께 써요(로그인·API 키는 Pages Functions). 흑백·회색만 쓰는 Redash 구조(왼쪽 스키마, 가운데 에디터, 아래 결과)예요.

- **쿼리**: SQL 에디터(⌘/Ctrl+Enter 실행, ⌘/Ctrl+S 저장). `{{이름}}` 을 쓰면 입력 칸이 생겨요. 결과는 표(열 정렬)와 차트, CSV 전체 내려받기
- **조건으로 만들기**: 표·열·조건을 골라 SQL 을 만들어 주는 도우미
- **저장한 쿼리**: 폴더로 나누고 즐겨찾기(★). 기본 분석 16개가 5개 폴더에 미리 들어 있어요(고칠 수 없고 "내 쿼리로 복사"). 내 쿼리는 이 브라우저에 저장되고, 내보내기/가져오기로 팀원과 나눠요
- **관리**: 상담원 폰이 드라이브에 올리는 콜로그·문자 백업과 녹취가 어제까지 올라왔는지, 최근 14일 중 빠진 날짜가 있는지 한눈에 보기(`uploads.json`, 매일 적재 때 점검)
- **데이터·API**: 표별 Parquet 파일 받기, 서비스 토큰으로 스크립트에서 받는 방법
- 고객 전체 번호는 데이터에 들어 있지 않아요(번호 해시와 고객 ID 만)

기본 분석은 `presets.json` 에서 고쳐요(제목, 폴더, 설명, 즐겨찾기 `fav`, 매개변수). 고친 뒤 `tests/test_site_presets.py` 가 모두 실행되는지 확인해요.

## 로컬에서 보기
```bash
python3 -m http.server 8788 --bind 127.0.0.1 --directory site   # http://127.0.0.1:8788/
```

## 데이터 만들기
```bash
pip install duckdb
python -m scripts.export_shared_db     # 개인정보를 빼고, 남았는지 검사 (남아 있으면 멈춤)
python -m scripts.export_parquet       # site/data/*.parquet + manifest.json
```

## Cloudflare 에 올리기 (무료, 카드 등록 없음) — <Cloudflare 계정 이메일> 계정
Cloudflare Access(결제 수단 등록이 필요)를 쓰지 않고, **사이트 자체 로그인**으로 잠가요.
- 로그인할 수 있는 사람은 **a@example.com, b@example.com 두 명**이에요(`deploy/wrangler.toml` 의 `ALLOWED_EMAILS`). 목록에서 빠지면 로그인 쿠키가 있어도 바로 막혀요.
- 비밀번호는 해시로만 저장하고(12자 이상), 5번 틀리면 15분 잠가요. 로그인 쿠키는 12시간, HttpOnly·Secure·SameSite 로 보호돼요.
- 로그인 설정(`SESSION_SECRET`)이 없거나 비밀번호가 없으면 아무도 못 들어가요(기본이 차단).
- 한계: 비밀번호 방식이라 계정 보호(2단계 인증 등)는 Access 보다 약해요. 비밀번호를 길고 무작위로 정하고, 유출이 의심되면 바로 바꾸세요.

1. 도구 준비(한 번만): `cd deploy && npm install --cache ~/.cache/miso-npm`
2. 프로젝트 만들기(한 번만): `cd deploy && ./node_modules/.bin/wrangler pages project create miso-analytics --production-branch main`
3. 배포: `scripts/publish_site.sh` (공유용 DB 만들기 → 개인정보 검사 → Parquet → 배포. 처음엔 로그인 서명 비밀값도 만들어요)
4. **비밀번호 정하기**(각자, 본인 터미널에서. 채팅에 붙여넣지 마세요):
   - `cd deploy && node tools/set-password.mjs a@example.com` → 화면에 안 보이게 입력(12자 이상, 두 번)
   - `node tools/set-password.mjs b@example.com --generate` → 무작위 비밀번호를 만들어 한 번만 보여 줘요. 안전하게 전달하고, 받은 사람은 로그인 후 **데이터·API → 내 계정**에서 바꾸게 하세요.
5. `https://miso-analytics.pages.dev` 로 들어가 로그인.

비밀번호를 잊으면 4번을 다시 실행하면 돼요(새 비밀번호로 덮어써요). 허용 목록을 바꾸려면 `ALLOWED_EMAILS` 를 고치고 다시 배포하세요.
로컬에서 시험하려면 `cd deploy && node tools/set-password.mjs <이메일> --local --generate` 후 `./node_modules/.bin/wrangler pages dev --port 8790`.

## API 키 (프로그램에서 쓰기)
화면의 **데이터·API → API 키**에서 이름을 적고 **새 키 발급**을 누르면 돼요. "발급됐어요"와 함께 키가 한 번만 보이고, 복사해서 써요.
- 발급·폐기는 이 사이트를 볼 수 있는 사람만 해요(`deploy/wrangler.toml` 의 `KEY_ISSUERS`, 비우면 `ALLOWED_EMAILS` 와 같아요). 한 명만 발급하게 하려면 그 이메일만 적으세요.
- 각자 자기 키만 보고 폐기해요. 한 사람당 5개까지, 90일 뒤 저절로 없어져요.
- 저장소에는 키의 **해시만** 있어서 키 원문은 아무도 다시 볼 수 없어요. 허용 목록에서 빠진 사람의 키는 바로 무효예요.
- 쓰는 법: `curl -H "Authorization: Bearer <키>" https://miso-analytics.pages.dev/api/v1/data/order_funnel.parquet`, 표 목록은 `/api/v1/tables`.
- 폐기는 목록의 **폐기**를 두 번 누르면 돼요. 폐기가 전 세계에 퍼지는 데 길면 1분쯤 걸릴 수 있어요(Cloudflare KV 특성).

## 매일 자동 갱신
`scripts/publish_site.sh` 를 launchd 로 매일 돌리면 돼요(백메가 적재 12:00 뒤, 예: 12:30). 이 Mac 이 켜져 있어야 해요.

## 한계
- 파일 하나가 25MB 를 넘으면 Pages 에 못 올려요(지금은 calls 12MB 가 가장 커요). 넘으면 연도별로 나눠요.
- 화면에는 앞 500행씩 보이고, CSV 에는 전체가 들어가요. 브라우저 메모리 때문에 수십만 행 이상은 기간을 좁혀 받으세요.
- 접근을 허용한 사람과 그 사람의 API 키는 Parquet 파일 전체를 받을 수 있어요. 상담원 이름·성과·입퇴사일이 들어 있으니 허용 범위를 정하세요.
- 저장한 쿼리는 브라우저별이에요. 다른 PC 나 브라우저로 옮기려면 내보내기/가져오기를 써요.
