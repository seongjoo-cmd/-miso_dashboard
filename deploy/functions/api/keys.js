// 내 API 키 목록(GET)과 새 키 발급(POST). 사람(로그인한 허용 사용자)만 쓸 수 있다.
import { createKey, listKeys } from "../../lib/keys.js";
import { parseEmails } from "../../lib/emails.js";

const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
export const canIssue = (env, email) => !!email && parseEmails(env.KEY_ISSUERS || env.ALLOWED_EMAILS).includes(email);

export async function onRequestGet({ env, data }) {
  if (!canIssue(env, data.email)) return json({ error: "키를 발급할 수 있는 사용자가 아니에요." }, 403);
  return json({ keys: await listKeys(env.KEYS, data.email) });
}
export async function onRequestPost({ request, env, data }) {
  if (!canIssue(env, data.email)) return json({ error: "키를 발급할 수 있는 사용자가 아니에요." }, 403);
  // 다른 사이트에서 몰래 누르는 것을 막는다: 같은 사이트에서 보낸 JSON 요청만 받는다.
  const origin = request.headers.get("Origin");
  if ((origin && origin !== new URL(request.url).origin) || !(request.headers.get("content-type") || "").includes("application/json")) return json({ error: "허용되지 않은 요청이에요." }, 403);
  let name = ""; try { name = (await request.json()).name || ""; } catch {}
  try { const { key, meta } = await createKey(env.KEYS, data.email, name); return json({ key, meta }, 201); }
  catch (e) { return json({ error: e.message }, 400); }
}
