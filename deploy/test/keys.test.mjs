import test from "node:test";
import assert from "node:assert/strict";
import { createKey, listKeys, revokeKey, verifyKey, sha256Hex, MAX_KEYS_PER_USER } from "../lib/keys.js";
import { onRequest } from "../functions/_middleware.js";
import { onRequestPost as issue } from "../functions/api/keys.js";

class FakeKV {
  constructor() { this.m = new Map(); }
  async put(k, v) { this.m.set(k, v); }
  async get(k, type) { const v = this.m.get(k); return v === undefined ? null : type === "json" ? JSON.parse(v) : v; }
  async delete(k) { this.m.delete(k); }
  async list({ prefix }) { return { keys: [...this.m.keys()].filter(k => k.startsWith(prefix)).map(name => ({ name })) }; }
}
const A = "a@example.com", B = "b@example.com";

test("발급한 키는 해시만 저장하고, 확인·목록·폐기가 된다", async () => {
  const kv = new FakeKV();
  const { key, meta } = await createKey(kv, A, "내 노트북");
  assert.match(key, /^mk_[A-Za-z0-9_-]{32}$/);
  assert.equal(JSON.stringify([...kv.m.entries()]).includes(key), false);              // 저장소 어디에도 키 원문이 없다
  assert.equal(kv.m.has("h:" + await sha256Hex(key)), true);
  assert.deepEqual((await verifyKey(kv, key, [A, B])).email, A);
  assert.equal((await listKeys(kv, A)).length, 1);
  assert.equal((await listKeys(kv, A))[0].hash, undefined);                             // 목록에 해시도 안 나온다
  assert.equal((await listKeys(kv, B)).length, 0);                                      // 남의 키는 안 보인다
  assert.equal(await revokeKey(kv, B, meta.id), false);                                 // 남의 키는 못 지운다
  assert.equal(await revokeKey(kv, A, meta.id), true);
  assert.equal(await verifyKey(kv, key, [A, B]), null);                                 // 폐기 후엔 무효
});

test("잘못된 키·허용 목록에서 빠진 사람·개수 제한", async () => {
  const kv = new FakeKV();
  const { key } = await createKey(kv, A, "x");
  assert.equal(await verifyKey(kv, key, [B]), null);                                    // 허용 목록에서 빠지면 즉시 무효
  for (const bad of ["", "mk_짧음", "mk_" + "a".repeat(31), "xx_" + "a".repeat(32), undefined]) assert.equal(await verifyKey(kv, bad, [A]), null);
  for (let i = 1; i < MAX_KEYS_PER_USER; i++) await createKey(kv, A, "k" + i);
  await assert.rejects(createKey(kv, A, "초과"), /까지/);
});

const env = kv => ({ ALLOWED_EMAILS: `${A},${B}`, KEYS: kv, SESSION_SECRET: "test-secret-0123456789" });
const call = (path, headers, e) => { let nexted = false; const ctx = { request: new Request("https://miso-analytics.pages.dev" + path, { headers }), env: e, data: {}, next: async () => { nexted = true; return new Response("ok"); } }; return onRequest(ctx).then(r => ({ status: r.status, nexted, ctx })); };

test("/api/v1 은 API 키가 맞아야 열리고, API 키로는 사람용 주소를 못 연다", async () => {
  const kv = new FakeKV(), { key } = await createKey(kv, A, "t"), e = env(kv);
  assert.equal((await call("/api/v1/tables", { Authorization: `Bearer ${key}` }, e)).nexted, true);
  assert.equal((await call("/api/v1/tables", {}, e)).status, 401);
  assert.equal((await call("/api/v1/tables", { Authorization: "Bearer mk_" + "a".repeat(32) }, e)).status, 401);
  assert.equal((await call("/data/calls.parquet", { Authorization: `Bearer ${key}` }, e)).status, 401);   // 로그인 쿠키가 아니라서
  assert.equal((await call("/api/keys", { Authorization: `Bearer ${key}` }, e)).status, 401);             // 키로 키를 만들 수는 없다
});

test("키 발급: 다른 사이트에서 보낸 요청과 허용 안 된 사용자는 거절", async () => {
  const kv = new FakeKV(), e = { ...env(kv), KEY_ISSUERS: A };
  const post = (email, headers = {}) => issue({ request: new Request("https://miso-analytics.pages.dev/api/keys", { method: "POST", headers: { "content-type": "application/json", ...headers }, body: JSON.stringify({ name: "n" }) }), env: e, data: { email } });
  assert.equal((await post(A)).status, 201);
  assert.equal((await post(B)).status, 403);                                                 // KEY_ISSUERS 에 없으면 발급 불가(로그인은 가능)
  assert.equal((await post(A, { Origin: "https://evil.example" })).status, 403);              // 다른 사이트에서 몰래
});

import { onRequestGet as getTable } from "../functions/api/v1/data/[table].js";
test("표 목록에 없는 이름은 받을 수 없다 (없는 주소에 첫 페이지가 돌아와도 속지 않는다)", async () => {
  const assets = { fetch: async u => new URL(u).pathname === "/data/manifest.json" ? new Response(JSON.stringify({ tables: { order_funnel: {} } })) : new Response("<html>첫 페이지</html>", { status: 200 }) };
  const get = t => getTable({ request: new Request("https://x/api/v1/data/" + t), env: { ASSETS: assets }, params: { table: t } });
  assert.equal((await get("order_funnel.parquet")).status, 200);
  assert.equal((await get("nothing.parquet")).status, 404);          // 에셋이 200 으로 답해도 목록에 없으면 거절
  assert.equal((await get("../etc.parquet")).status, 400);
  assert.equal((await get("calls.csv")).status, 400);
});
