/**
 * 本地自测：模拟 EdgeOne Makers Edge Functions 运行时，直接调用
 * edge-functions/records.js 与 ping.js 的 handler，验证契约 C1–C4。
 *
 * 用法：node tests/local-harness.mjs
 * 覆盖：token 鉴权 / received 语义（新增、已持有、混合、全拒绝）/ 按 id 去重 /
 *       GET 返回结构 / KV 未绑定报错 / 坏 JSON / 空数组 / 裸全局 KV 兼容。
 */
import assert from 'node:assert/strict';
import { onRequestPost, onRequestGet } from '../edge-functions/records.js';
import { onRequestGet as pingGet } from '../edge-functions/ping.js';

function makeMockKv(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    async get(key, opts) {
      if (!data.has(key)) return null;
      const v = data.get(key);
      if (opts && opts.type === 'json') return JSON.parse(v);
      return v;
    },
    async put(key, value) {
      data.set(key, typeof value === 'string' ? value : JSON.stringify(value));
    },
    async delete(key) { data.delete(key); },
  };
}

function makeContext(url, method, body, kv, env) {
  return {
    request: {
      url,
      method,
      json: async () => {
        if (typeof body === 'string') {
          return JSON.parse(body); // 坏 JSON 会抛，模拟真实行为
        }
        return body;
      },
    },
    env: env || {},
    params: {},
    waitUntil: () => {},
    _kv: kv,
  };
}

// 让 records.js 里的 getKv 拿到 mock：通过 env.afu_kv 注入。
function runPost(url, body, kv, env) {
  const ctx = makeContext(url, 'POST', body, kv, env);
  ctx.env = Object.assign({}, env, { afu_kv: kv });
  return onRequestPost(ctx);
}

function runGet(url, kv, env) {
  const ctx = makeContext(url, 'GET', null, kv, env);
  ctx.env = Object.assign({}, env, { afu_kv: kv });
  return onRequestGet(ctx);
}

async function readJson(res) {
  return JSON.parse(await res.text());
}

const TOKEN = 'test-token-123';
const ENV = { EDGEONE_TOKEN: TOKEN };
const rec = (id, w) => ({ id, time: '2026-12-08T10:00:00Z', unit: 'kg', weight_kg: w, syncedAt: null });

let passed = 0;
function ok(name) { passed++; console.log(`  ok  ${name}`); }

// ---- 1. token 鉴权 ----
{
  const kv = makeMockKv();
  const res = await runPost(`https://x/records`, { records: [rec('a1', 60)] }, kv, ENV);
  assert.equal(res.status, 401);
  assert.equal((await readJson(res)).error, 'unauthorized');
  const res2 = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60)] }, kv, ENV);
  assert.equal(res2.status, 200);
  ok('token 校验：无 token 401，带 token 200');
}

// ---- 2. 未配置 token 时放行（本地联调）----
{
  const kv = makeMockKv();
  const res = await runPost(`https://x/records`, { records: [rec('a1', 60)] }, kv, {});
  assert.equal(res.status, 200);
  assert.equal((await readJson(res)).received, 1);
  ok('未配置 EDGEONE_TOKEN 时放行');
}

// ---- 3. received：新增 + 已持有 + 混合 ----
{
  const kv = makeMockKv();
  const r1 = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60), rec('a2', 61)] }, kv, ENV);
  assert.equal((await readJson(r1)).received, 2); // 两条新增
  const r2 = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60)] }, kv, ENV);
  assert.equal((await readJson(r2)).received, 1); // 已持有也计数（契约 C3）
  const r3 = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60), rec('a3', 62)] }, kv, ENV);
  assert.equal((await readJson(r3)).received, 2); // 混合：1 持有 + 1 新增
  const r4 = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60)] }, kv, ENV);
  assert.equal((await readJson(r4)).total, 3); // 去重：a1/a2/a3 三条 id，总数仍为 3
  ok('received 语义：新增/已持有/混合都正确，按 id 去重');
}

// ---- 4. 全部被校验拒绝 → received 0 ----
{
  const kv = makeMockKv();
  const res = await runPost(`https://x/records?token=${TOKEN}`, { records: [{ id: 'x' }, { id: 'y', weight_kg: null }] }, kv, ENV);
  const data = await readJson(res);
  assert.equal(data.received, 0);
  assert.equal(data.rejected, 2);
  ok('全部被拒绝 → received 0（诚实值）');
}

// ---- 5. GET 返回结构 ----
{
  const kv = makeMockKv();
  await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60), rec('a2', 61)] }, kv, ENV);
  const res = await runGet(`https://x/records?token=${TOKEN}`, kv, ENV);
  assert.equal(res.status, 200);
  const data = await readJson(res);
  assert.equal(data.total, 2);
  assert.equal(data.records.length, 2);
  assert.equal(data.records[0].id, 'a1');
  ok('GET 返回 {records:[...], total}');
}

// ---- 6. 坏 JSON / 空数组 ----
{
  const kv = makeMockKv();
  const res = await runPost(`https://x/records?token=${TOKEN}`, '{bad json', kv, ENV);
  assert.equal(res.status, 400);
  assert.equal((await readJson(res)).error, 'invalid_json');
  const res2 = await runPost(`https://x/records?token=${TOKEN}`, { records: [] }, kv, ENV);
  const d2 = await readJson(res2);
  assert.equal(d2.received, 0); // 空批次 received 0
  ok('坏 JSON 400；空数组 received 0');
}

// ---- 7. KV 未绑定 → 500 ----
{
  const res = await runPost(`https://x/records?token=${TOKEN}`, { records: [rec('a1', 60)] }, null, ENV);
  assert.equal(res.status, 500);
  assert.equal((await readJson(res)).error, 'kv_not_bound');
  ok('KV 未绑定 → 500 kv_not_bound');
}

// ---- 8. 裸全局 KV 兼容（官方模板注入形态）----
{
  const kv = makeMockKv();
  globalThis.afu_kv = kv;
  const ctx = makeContext(`https://x/records?token=${TOKEN}`, 'POST', { records: [rec('a1', 60)] }, kv, ENV);
  // 不注入 env.afu_kv，只靠裸全局
  const res = await onRequestPost(ctx);
  assert.equal(res.status, 200);
  assert.equal((await readJson(res)).received, 1);
  delete globalThis.afu_kv;
  ok('裸全局 afu_kv 兼容（官方模板注入形态）');
}

// ---- 9. ping 免鉴权 ----
{
  const res = pingGet(makeContext('https://x/ping', 'GET', null, null, ENV));
  assert.equal(res.status, 200);
  const data = await readJson(res);
  assert.equal(data.ok, true);
  assert.equal(typeof data.ms, 'number');
  ok('GET /ping 免鉴权返回 {ok:true,ms,detail}');
}

console.log(`\n${passed} 项全部通过`);
