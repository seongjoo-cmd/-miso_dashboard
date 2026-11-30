// 비밀번호 바꾸기: 지금 비밀번호가 맞아야 하고, 새 비밀번호는 12자 이상.
import { hashPassword, checkPassword, MIN_PASSWORD, lockedFor, recordFailure, clearFailures, sameOrigin, signSession, setCookie } from "../../lib/auth.js";

const json = (body, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...headers } });

export async function onRequestPost({ request, env, data }) {
  if (!sameOrigin(request) || !(request.headers.get("content-type") || "").includes("application/json")) return json({ error: "허용되지 않은 요청이에요." }, 403);
  let b = {}; try { b = await request.json(); } catch {}
  const cur = String(b.current || ""), next = String(b.next || ""), id = `e:${data.email}`;
  if (await lockedFor(env.KEYS, id)) return json({ error: "비밀번호를 여러 번 틀려서 잠겼어요. 잠시 뒤에 다시 해 보세요." }, 429);
  const rec = await env.KEYS.get(`pw:${data.email}`, "json");
  if (!rec || !(await checkPassword(cur, rec))) { await recordFailure(env.KEYS, id); return json({ error: "지금 비밀번호가 맞지 않아요." }, 401); }
  await clearFailures(env.KEYS, id);
  if (next.length < MIN_PASSWORD) return json({ error: `새 비밀번호는 ${MIN_PASSWORD}자 이상이어야 해요.` }, 400);
  if (next === cur) return json({ error: "지금 비밀번호와 다른 비밀번호를 쓰세요." }, 400);
  if (rec.temp && rec.expires && Date.now() > rec.expires) return json({ error: "임시 비밀번호가 만료됐어요. 관리자에게 다시 설정해 달라고 하세요." }, 401);
  await env.KEYS.put(`pw:${data.email}`, JSON.stringify({ ...(await hashPassword(next)), updated: new Date().toISOString() }));   // temp 표시는 없어진다
  if (!data.mustChange) return json({ ok: true });
  const hours = Number(env.SESSION_HOURS) || 12;      // 임시 비밀번호로 들어온 사람은 바꾸는 즉시 정상 로그인 상태로
  return json({ ok: true, changed: true }, 200, { "set-cookie": setCookie(await signSession(env.SESSION_SECRET, data.email, hours), hours, new URL(request.url).protocol === "https:") });
}
