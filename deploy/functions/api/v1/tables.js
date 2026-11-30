// API 키로 받는 표 목록(표 이름, 행 수, 열, 기간).
export async function onRequestGet({ request, env }) {
  const r = await env.ASSETS.fetch(new URL("/data/manifest.json", request.url));
  return new Response(r.body, { status: r.status, headers: { "content-type": "application/json; charset=utf-8" } });
}
