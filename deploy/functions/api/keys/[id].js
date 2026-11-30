// 내 API 키 하나를 폐기한다. 남의 키는 지울 수 없다(저장소 키가 이메일로 나뉘어 있다).
import { revokeKey } from "../../../lib/keys.js";
import { canIssue } from "../keys.js";

export async function onRequestDelete({ request, env, data, params }) {
  const json = (b, s = 200) => new Response(JSON.stringify(b), { status: s, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
  if (!canIssue(env, data.email)) return json({ error: "권한이 없어요." }, 403);
  const origin = request.headers.get("Origin");
  if (origin && origin !== new URL(request.url).origin) return json({ error: "허용되지 않은 요청이에요." }, 403);
  return (await revokeKey(env.KEYS, data.email, String(params.id))) ? json({ ok: true }) : json({ error: "키를 찾지 못했어요." }, 404);
}
