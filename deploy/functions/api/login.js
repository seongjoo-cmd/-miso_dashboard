// 로그인: 이메일과 비밀번호가 맞으면 12시간짜리 로그인 쿠키를 준다.
import { parseEmails } from "../../lib/emails.js";
import { hashPassword, checkPassword, signSession, setCookie, lockedFor, recordFailure, clearFailures, sameOrigin } from "../../lib/auth.js";

const json = (body, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...headers } });

export async function onRequestPost({ request, env }) {
  if (!sameOrigin(request) || !(request.headers.get("content-type") || "").includes("application/json")) return json({ error: "허용되지 않은 요청이에요." }, 403);
  if (!env.SESSION_SECRET || !env.KEYS) return json({ error: "로그인 설정이 아직 끝나지 않았어요." }, 503);
  let b = {}; try { b = await request.json(); } catch {}
  const email = String(b.email || "").trim().toLowerCase(), password = String(b.password || "");
  const ids = [`e:${email.slice(0, 80)}`, `i:${request.headers.get("CF-Connecting-IP") || "?"}`];
  for (const id of ids) { const wait = await lockedFor(env.KEYS, id); if (wait) return json({ error: `로그인을 여러 번 틀려서 잠겼어요. ${Math.ceil(wait / 60)}분 뒤에 다시 해 보세요.` }, 429, { "retry-after": String(wait) }); }
  const rec = parseEmails(env.ALLOWED_EMAILS).includes(email) ? await env.KEYS.get(`pw:${email}`, "json") : null;
  const ok = rec ? await checkPassword(password, rec) : (await hashPassword(password), false);   // 없는 사용자도 같은 시간이 걸리게
  if (!ok) { for (const id of ids) await recordFailure(env.KEYS, id); return json({ error: "이메일 또는 비밀번호가 맞지 않아요." }, 401); }
  // 임시 비밀번호(관리자가 처음 정해 준 것): 기한이 지나면 못 쓰고, 맞아도 비밀번호를 바꾸는 화면만 열린다.
  if (rec.temp && rec.expires && Date.now() > rec.expires) return json({ error: "임시 비밀번호가 만료됐어요. 관리자에게 다시 설정해 달라고 하세요." }, 401);
  for (const id of ids) await clearFailures(env.KEYS, id);
  const mustChange = !!rec.temp, hours = mustChange ? 1 : (Number(env.SESSION_HOURS) || 12);
  return json({ ok: true, email, mustChange }, 200, { "set-cookie": setCookie(await signSession(env.SESSION_SECRET, email, hours, Date.now(), mustChange), hours, new URL(request.url).protocol === "https:") });
}
