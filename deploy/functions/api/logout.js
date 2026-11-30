import { clearCookie } from "../../lib/auth.js";
export async function onRequestPost({ request }) {
  return new Response(JSON.stringify({ ok: true }), { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "set-cookie": clearCookie(new URL(request.url).protocol === "https:") } });
}
