import test from "node:test";
import assert from "node:assert/strict";
import { hashPassword, checkPassword, signSession, readSession, cookieValue, safeNext, lockedFor, recordFailure, clearFailures, MAX_FAILS } from "../lib/auth.js";
import { onRequest } from "../functions/_middleware.js";
import { onRequestPost as login } from "../functions/api/login.js";
import { onRequestPost as changePw } from "../functions/api/password.js";

class FakeKV {
  constructor() { this.m = new Map(); }
  async put(k, v) { this.m.set(k, v); }
  async get(k, type) { const v = this.m.get(k); return v === undefined ? null : type === "json" ? JSON.parse(v) : v; }
  async delete(k) { this.m.delete(k); }
  async list({ prefix }) { return { keys: [...this.m.keys()].filter(k => k.startsWith(prefix)).map(name => ({ name })) }; }
}
const A = "a@example.com", B = "b@example.com", ORIGIN = "https://miso-analytics.pages.dev";
const SECRET = "test-secret-0123456789";

test("비밀번호는 해시로만 저장되고, 맞을 때만 통과한다", async () => {
  const rec = await hashPassword("올바른-비밀번호-12345");
  assert.equal(JSON.stringify(rec).includes("올바른"), false);
  assert.equal(await checkPassword("올바른-비밀번호-12345", rec), true);
  assert.equal(await checkPassword("올바른-비밀번호-12346", rec), false);
  assert.notEqual((await hashPassword("같은비밀번호입니다1234")).hash, (await hashPassword("같은비밀번호입니다1234")).hash);   // 소금(salt)이 달라서
});

test("로그인 쿠키: 서명·만료·변조", async () => {
  const c = await signSession(SECRET, A, 12);
  assert.deepEqual(await readSession(SECRET, c), { email: A, mustChange: false });
  assert.equal(await readSession("다른-비밀값", c), null);                                   // 다른 비밀값으로는 못 읽는다
  assert.equal(await readSession(SECRET, c, Date.now() + 13 * 3600_000), null);              // 12시간 뒤 만료
  const [p, s] = c.split(".");
  const forged = Buffer.from(JSON.stringify({ e: B, x: Date.now() + 1e9 })).toString("base64url") + "." + s;
  assert.equal(await readSession(SECRET, forged), null);                                      // 이메일을 바꿔치기하면 서명이 안 맞는다
  for (const bad of ["", "abc", "a.b", undefined]) assert.equal(await readSession(SECRET, bad), null);
  assert.equal(cookieValue("a=1; miso_session=XYZ; b=2"), "XYZ");
  assert.equal(safeNext("/data?x=1"), "/data?x=1");
  for (const bad of ["//evil.example", "https://evil.example", "/\\evil", "", undefined]) assert.equal(safeNext(bad), "/");
});

test("로그인 실패 5번이면 잠기고, 성공하면 풀린다", async () => {
  const kv = new FakeKV(), now = Date.now();
  for (let i = 0; i < MAX_FAILS - 1; i++) await recordFailure(kv, "e:x", now);
  assert.equal(await lockedFor(kv, "e:x", now), 0);
  await recordFailure(kv, "e:x", now);
  assert.ok(await lockedFor(kv, "e:x", now) > 800);
  assert.equal(await lockedFor(kv, "e:x", now + 16 * 60_000), 0);                              // 15분 뒤엔 풀림
  await clearFailures(kv, "e:x"); assert.equal(await lockedFor(kv, "e:x", now), 0);
});

async function setup() {
  const kv = new FakeKV(), env = { ALLOWED_EMAILS: `${A}, ${B}`, SESSION_SECRET: SECRET, KEYS: kv };
  await kv.put(`pw:${A}`, JSON.stringify(await hashPassword("gyeongho-password-1")));
  await kv.put(`pw:${B}`, JSON.stringify(await hashPassword("dahyun-password-12345")));
  await kv.put("pw:intruder@example.com", JSON.stringify(await hashPassword("intruder-password-1")));   // 허용 목록에 없는 사람이 저장소에 있어도
  return { kv, env };
}
const post = (path, body, env, headers = {}) => login({ request: new Request(ORIGIN + path, { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify(body) }), env });
const gate = (path, headers, env, method = "GET") => { let passed = false; return onRequest({ request: new Request(ORIGIN + path, { method, headers }), env, data: {}, next: async () => { passed = true; return new Response("ok"); } }).then(r => ({ r, passed })); };

test("로그인: 허용된 두 사람만 들어온다", async () => {
  const { env } = await setup();
  assert.equal((await post("/api/login", { email: A, password: "gyeongho-password-1" }, env)).status, 200);
  assert.equal((await post("/api/login", { email: B.toUpperCase(), password: "dahyun-password-12345" }, env)).status, 200);   // 대소문자 무시
  assert.equal((await post("/api/login", { email: A, password: "틀린-비밀번호-12345" }, env)).status, 401);
  assert.equal((await post("/api/login", { email: "intruder@example.com", password: "intruder-password-1" }, env)).status, 401);   // 목록에 없으면 비밀번호가 맞아도 거절
  assert.equal((await post("/api/login", { email: A, password: "gyeongho-password-1" }, env, { Origin: "https://evil.example" })).status, 403);
  const r = await post("/api/login", { email: A, password: "gyeongho-password-1" }, env);
  assert.match(r.headers.get("set-cookie"), /miso_session=.+; Path=\/; HttpOnly; SameSite=Lax; Max-Age=43200; Secure/);
});

test("로그인 5번 틀리면 올바른 비밀번호도 잠긴다", async () => {
  const { env } = await setup();
  for (let i = 0; i < MAX_FAILS; i++) assert.equal((await post("/api/login", { email: A, password: "x-wrong-password-" + i }, env)).status, 401);
  assert.equal((await post("/api/login", { email: A, password: "gyeongho-password-1" }, env)).status, 429);
});

test("문: 로그인 쿠키가 있어야 열리고, 목록에서 빠지면 바로 막힌다", async () => {
  const { env } = await setup();
  const cookie = "miso_session=" + await signSession(SECRET, A, 12);
  assert.equal((await gate("/data/calls.parquet", { Cookie: cookie }, env)).passed, true);
  const page = await gate("/", { Accept: "text/html" }, env);                                   // 로그인 안 한 사람의 화면 요청 → 로그인 화면으로
  assert.equal(page.r.status, 302); assert.match(page.r.headers.get("location"), /^\/login\?next=%2F$/);
  const data = await gate("/data/calls.parquet", { Accept: "*/*" }, env);                        // 로그인 안 한 사람의 데이터 요청 → 401
  assert.equal(data.r.status, 401); assert.equal(data.passed, false);
  assert.equal((await gate("/data/calls.parquet", { Cookie: "miso_session=fake.fake" }, env)).r.status, 401);
  const removed = { ...env, ALLOWED_EMAILS: B };                                                // 허용 목록에서 빠짐
  assert.equal((await gate("/data/calls.parquet", { Cookie: cookie }, removed)).passed, false);
  assert.equal((await gate("/login", {}, env)).passed, true);                                    // 로그인 화면은 누구나
  assert.equal((await gate("/api/login", {}, env, "POST")).passed, true);
});

test("설정(SESSION_SECRET)이 없으면 모두 막는다", async () => {
  const { env } = await setup();
  const closed = { ...env, SESSION_SECRET: "" };
  assert.equal((await gate("/", { Accept: "text/html", Cookie: "miso_session=" + await signSession(SECRET, A, 12) }, closed)).r.status, 503);
  assert.equal((await gate("/login", {}, closed)).passed, true);                                 // 로그인 화면 자체는 열려 있지만 로그인은 안 된다
  assert.equal((await post("/api/login", { email: A, password: "gyeongho-password-1" }, closed)).status, 503);
});

test("비밀번호 바꾸기", async () => {
  const { env, kv } = await setup();
  const call = (body, email = A) => changePw({ request: new Request(ORIGIN + "/api/password", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }), env, data: { email } });
  assert.equal((await call({ current: "틀린-비밀번호-12345", next: "새-비밀번호-1234567" })).status, 401);
  assert.equal((await call({ current: "gyeongho-password-1", next: "짧음" })).status, 400);
  assert.equal((await call({ current: "gyeongho-password-1", next: "gyeongho-password-1" })).status, 400);
  assert.equal((await call({ current: "gyeongho-password-1", next: "새-비밀번호-1234567" })).status, 200);
  assert.equal((await post("/api/login", { email: A, password: "새-비밀번호-1234567" }, env)).status, 200);
  assert.equal((await post("/api/login", { email: A, password: "gyeongho-password-1" }, env)).status, 401);   // 예전 비밀번호는 무효
  assert.equal(JSON.stringify([...kv.m.values()]).includes("새-비밀번호"), false);
});

test("임시 비밀번호(1234): 데이터는 못 보고, 비밀번호를 바꿔야 정상 로그인이 된다", async () => {
  const { env, kv } = await setup();
  await kv.put(`pw:${A}`, JSON.stringify({ ...(await hashPassword("1234")), temp: true, expires: Date.now() + 24 * 3600_000 }));
  const r = await post("/api/login", { email: A, password: "1234" }, env);
  assert.equal(r.status, 200); assert.equal((await r.json()).mustChange, true);
  const cookie = r.headers.get("set-cookie").split(";")[0];
  assert.equal((await readSession(SECRET, cookieValue(cookie)))?.mustChange, true);
  // 임시 상태에서는 화면·데이터·키 발급이 모두 막히고, 비밀번호 바꾸기만 열린다
  const page = await gate("/", { Accept: "text/html", Cookie: cookie }, env); assert.equal(page.r.status, 302); assert.equal(page.r.headers.get("location"), "/change-password");
  for (const path of ["/data/calls.parquet", "/api/keys", "/data/manifest.json"]) { const g = await gate(path, { Cookie: cookie }, env); assert.equal(g.r.status, 403); assert.equal(g.passed, false); }
  assert.equal((await gate("/change-password", { Accept: "text/html", Cookie: cookie }, env)).passed, true);
  assert.equal((await gate("/api/password", { Cookie: cookie }, env, "POST")).passed, true);
  // 바꾸면 임시 표시가 없어지고 정상 쿠키가 나온다
  const ch = await changePw({ request: new Request(ORIGIN + "/api/password", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ current: "1234", next: "내가정한-비밀번호-2026" }) }), env, data: { email: A, mustChange: true } });
  assert.equal(ch.status, 200);
  const full = ch.headers.get("set-cookie").split(";")[0];
  assert.equal((await readSession(SECRET, cookieValue(full)))?.mustChange, false);
  assert.equal((await gate("/data/calls.parquet", { Cookie: full }, env)).passed, true);
  assert.equal((await post("/api/login", { email: A, password: "1234" }, env)).status, 401);               // 1234 는 더 이상 안 된다
  assert.equal((await (await post("/api/login", { email: A, password: "내가정한-비밀번호-2026" }, env)).json()).mustChange, false);
});

test("임시 비밀번호는 기한이 지나면 쓸 수 없고, 너무 짧은 새 비밀번호는 거절한다", async () => {
  const { env, kv } = await setup();
  await kv.put(`pw:${A}`, JSON.stringify({ ...(await hashPassword("1234")), temp: true, expires: Date.now() - 1000 }));
  const r = await post("/api/login", { email: A, password: "1234" }, env);
  assert.equal(r.status, 401); assert.match((await r.json()).error, /만료/);
  await kv.put(`pw:${A}`, JSON.stringify({ ...(await hashPassword("1234")), temp: true, expires: Date.now() + 1e6 }));
  const ch = await changePw({ request: new Request(ORIGIN + "/api/password", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ current: "1234", next: "짧음" }) }), env, data: { email: A, mustChange: true } });
  assert.equal(ch.status, 400);
});
