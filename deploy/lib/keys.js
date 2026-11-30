// API 키 발급·확인. 키 원문은 발급 순간에만 보여 주고, 저장소에는 SHA-256 해시만 둔다.
// 저장소(KV) 모양: "h:<해시>" → 키 확인용, "u:<이메일>:<id>" → 그 사람의 키 목록용. 둘 다 만료(기본 90일)가 지나면 저절로 사라진다.
const enc = new TextEncoder();
export const TTL_DAYS = 90;
export const MAX_KEYS_PER_USER = 5;
const KEY_RE = /^mk_[A-Za-z0-9_-]{32}$/;

export async function sha256Hex(text) {
  const d = await crypto.subtle.digest("SHA-256", enc.encode(text));
  return [...new Uint8Array(d)].map(b => b.toString(16).padStart(2, "0")).join("");
}
export function newKey() {
  const b = new Uint8Array(24); crypto.getRandomValues(b);
  return "mk_" + Buffer_b64url(b);
}
const Buffer_b64url = b => btoa(String.fromCharCode(...b)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const publicMeta = ({ hash, ...rest }) => rest;

export async function listKeys(kv, email) {
  const l = await kv.list({ prefix: `u:${email}:` }), out = [];
  for (const k of l.keys) { const v = await kv.get(k.name, "json"); if (v) out.push(publicMeta(v)); }
  return out.sort((a, b) => b.created.localeCompare(a.created));
}
export async function createKey(kv, email, name, now = Date.now()) {
  if ((await listKeys(kv, email)).length >= MAX_KEYS_PER_USER) throw new Error(`키는 ${MAX_KEYS_PER_USER}개까지 만들 수 있어요. 안 쓰는 키를 먼저 폐기하세요.`);
  const key = newKey(), hash = await sha256Hex(key), id = hash.slice(0, 12), ttl = TTL_DAYS * 86400;
  const meta = { id, email, name: String(name || "").trim().slice(0, 40) || "이름 없음", prefix: key.slice(0, 7) + "…",
    created: new Date(now).toISOString(), expires: new Date(now + ttl * 1000).toISOString(), hash };
  await kv.put("h:" + hash, JSON.stringify({ id, email }), { expirationTtl: ttl });
  await kv.put(`u:${email}:${id}`, JSON.stringify(meta), { expirationTtl: ttl });
  return { key, meta: publicMeta(meta) };
}
export async function revokeKey(kv, email, id) {
  const v = await kv.get(`u:${email}:${id}`, "json");
  if (!v) return false;
  await kv.delete("h:" + v.hash); await kv.delete(`u:${email}:${id}`);
  return true;
}
// 키 확인. 허용 목록에서 빠진 사람의 키는 바로 무효다.
export async function verifyKey(kv, token, allowedEmails) {
  if (!KEY_RE.test(String(token || ""))) return null;
  const v = await kv.get("h:" + await sha256Hex(token), "json");
  return v && allowedEmails.includes(v.email) ? v : null;
}
