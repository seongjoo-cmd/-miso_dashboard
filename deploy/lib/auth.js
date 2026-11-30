// 사이트 자체 로그인에 쓰는 도구: 비밀번호 해시, 로그인 쿠키(서명), 로그인 실패 제한.
// 비밀번호는 PBKDF2-SHA256 해시로만 저장한다. 반복 횟수는 Cloudflare 무료 플랜의 CPU 시간(요청당 10ms) 안에 들도록 낮게 잡았고,
// 그 대신 로그인 실패를 5번으로 제한하고 비밀번호는 12자 이상으로 받는다.
const enc = new TextEncoder();
export const PBKDF2_ITER = 10000;
export const MIN_PASSWORD = 12;
export const MAX_FAILS = 5;
export const LOCK_SEC = 900;
export const COOKIE = "miso_session";

export const b64 = buf => btoa(String.fromCharCode(...new Uint8Array(buf)));
export const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
const b64u = buf => b64(buf).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = s => unb64(s.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(s.length / 4) * 4, "="));

export async function hashPassword(password, salt = crypto.getRandomValues(new Uint8Array(16)), iter = PBKDF2_ITER) {
  const key = await crypto.subtle.importKey("raw", enc.encode(password), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt, iterations: iter }, key, 256);
  return { iter, salt: b64(salt), hash: b64(bits) };
}
function timingSafeEqual(a, b) { if (a.length !== b.length) return false; let d = 0; for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i]; return d === 0; }
export async function checkPassword(password, rec) {
  const h = await hashPassword(password, unb64(rec.salt), rec.iter);
  return timingSafeEqual(unb64(h.hash), unb64(rec.hash));
}

// ---- 로그인 쿠키: base64url(JSON{e: 이메일, x: 만료 ms}) + "." + base64url(HMAC-SHA256)
const hmacKey = (secret, usages) => crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, usages);
export async function signSession(secret, email, hours, now = Date.now(), mustChange = false) {
  const p = b64u(enc.encode(JSON.stringify({ e: email, x: now + hours * 3600_000, ...(mustChange ? { c: 1 } : {}) })));
  const sig = await crypto.subtle.sign("HMAC", await hmacKey(secret, ["sign"]), enc.encode(p));
  return `${p}.${b64u(sig)}`;
}
export async function readSession(secret, value, now = Date.now()) {
  const [p, s] = String(value || "").split(".");
  if (!secret || !p || !s) return null;
  try {
    if (!(await crypto.subtle.verify("HMAC", await hmacKey(secret, ["verify"]), unb64u(s), enc.encode(p)))) return null;
    const c = JSON.parse(new TextDecoder().decode(unb64u(p)));
    return c.e && c.x > now ? { email: c.e, mustChange: !!c.c } : null;
  } catch { return null; }
}
export const cookieValue = (header, name = COOKIE) => (String(header || "").split(/;\s*/).map(x => x.split("=")).find(([k]) => k === name) || [])[1] || "";
export const setCookie = (value, hours, secure) => `${COOKIE}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${Math.round(hours * 3600)}${secure ? "; Secure" : ""}`;
export const clearCookie = secure => `${COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0${secure ? "; Secure" : ""}`;

// ---- 로그인 실패 제한: 이메일별·접속 주소별로 5번 틀리면 15분 잠근다
export async function lockedFor(kv, id, now = Date.now()) {
  const r = await kv.get(`fl:${id}`, "json");
  return r && r.until && r.until > now ? Math.ceil((r.until - now) / 1000) : 0;
}
export async function recordFailure(kv, id, now = Date.now()) {
  const r = (await kv.get(`fl:${id}`, "json")) || { n: 0 };
  const n = (r.until && r.until <= now ? 0 : r.n) + 1;
  await kv.put(`fl:${id}`, JSON.stringify(n >= MAX_FAILS ? { n, until: now + LOCK_SEC * 1000 } : { n }), { expirationTtl: LOCK_SEC });
}
export const clearFailures = (kv, id) => kv.delete(`fl:${id}`);

// 로그인 뒤 돌아갈 주소는 이 사이트 안의 경로만 허용한다(다른 사이트로 보내는 것을 막는다)
export const safeNext = next => (typeof next === "string" && /^\/(?![/\\])/.test(next) ? next : "/");
export const sameOrigin = request => { const o = request.headers.get("Origin"); return !o || o === new URL(request.url).origin; };
