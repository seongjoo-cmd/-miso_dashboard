// 모든 요청이 지나가는 문.
//  - /api/v1/*          : 프로그램용. Authorization: Bearer mk_… (발급한 API 키)가 맞아야 한다.
//  - 로그인 화면·로그인 API : 누구나.
//  - 그 밖(화면·데이터)  : 로그인 쿠키가 맞고, 그 이메일이 허용 목록(ALLOWED_EMAILS)에 있어야 한다.
// 설정(SESSION_SECRET)이 없으면 모두 막는다(기본이 차단). 허용 목록에서 빠진 사람은 쿠키가 있어도 바로 막힌다.
import { parseEmails } from "../lib/emails.js";
import { verifyKey } from "../lib/keys.js";
import { readSession, cookieValue, COOKIE } from "../lib/auth.js";

const MUST_CHANGE_OK = new Set(["/change-password", "/change-password.html", "/api/password", "/api/logout", "/api/me"]);
const PUBLIC = new Set(["/login", "/login.html", "/api/login", "/api/logout", "/favicon.svg", "/robots.txt"]);
const deny = (status, msg, json = true) => new Response(json ? JSON.stringify({ error: msg }) : msg,
  { status, headers: { "content-type": json ? "application/json; charset=utf-8" : "text/plain; charset=utf-8", "cache-control": "no-store" } });

export async function onRequest(ctx) {
  const { request, env, next } = ctx, url = new URL(request.url), path = url.pathname, emails = parseEmails(env.ALLOWED_EMAILS);
  if (path.startsWith("/api/v1/")) {
    const m = /^Bearer (\S+)$/.exec(request.headers.get("Authorization") || "");
    const who = m && env.KEYS ? await verifyKey(env.KEYS, m[1], emails) : null;
    if (!who) return deny(401, "API 키가 없거나 맞지 않아요.");
    ctx.data.email = who.email;
    return noStore(await next());
  }
  if (PUBLIC.has(path)) return next();
  if (!env.SESSION_SECRET) return deny(503, "로그인 설정이 아직 끝나지 않아 닫혀 있어요.", false);
  const s = await readSession(env.SESSION_SECRET, cookieValue(request.headers.get("Cookie"), COOKIE));
  if (!s || !emails.includes(s.email)) {
    const wantsPage = request.method === "GET" && (request.headers.get("Accept") || "").includes("text/html");
    if (wantsPage) return new Response(null, { status: 302, headers: { Location: `/login?next=${encodeURIComponent(path + url.search)}`, "cache-control": "no-store" } });
    return deny(401, "로그인이 필요해요.");
  }
  ctx.data.email = s.email; ctx.data.mustChange = s.mustChange;
  if (s.mustChange && !MUST_CHANGE_OK.has(path) && path !== "/favicon.svg") {          // 임시 비밀번호로 들어온 사람: 먼저 비밀번호를 바꿔야 한다
    if (request.method === "GET" && (request.headers.get("Accept") || "").includes("text/html")) return new Response(null, { status: 302, headers: { Location: "/change-password", "cache-control": "no-store" } });
    return new Response(JSON.stringify({ error: "먼저 비밀번호를 바꿔야 해요.", code: "must_change" }), { status: 403, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
  }
  return noStore(await next());
}
function noStore(res) { const out = new Response(res.body, res); out.headers.set("cache-control", "private, no-cache"); return out; }
