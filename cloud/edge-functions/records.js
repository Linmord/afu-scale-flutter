/**
 * /records —— 体脂秤记录接收（POST）与拉取（GET）。
 *
 * POST {records:[...]} → {"received": n}
 *   n = 服务端已接受或已持有的条数（含重复投递）。契约 C3：只要 App 这次推的条目
 *   全部在库（哪怕是重复推送），n 也必须 >= 1，否则 App 认为失败、每次启动重推。
 *   只有「一条都没收进来」时才返回 0（如 body 非法、全部被校验拒绝）。
 *
 * GET → {"records":[...]}  按接收顺序返回全部记录，供 PC 拉取脚本消费。
 *   响应里只有 App 原始键，没有服务端注入字段（PC 元数据 _pc 由 PC 端自己加）。
 *
 * 鉴权：URL query ?token=，值取 Makers 环境变量 EDGEONE_TOKEN（控制台配置）。
 *   未配置 EDGEONE_TOKEN 时放行（本地联调用）；配置后必须常量时间匹配。
 * 去重：按 id 字符串（契约 C1/C3.1）；同 id 重复推送只更新内容、不追加，
 *   received 照常计数（已持有也算数）。
 *
 * KV：绑定命名空间时把运行时变量名设为 afu_kv（见 cloud/README.md）。
 *   兼容两种注入形态：context.env.afu_kv（绑定到环境变量）或裸全局 afu_kv（官方模板形态）。
 *   键 "records" = JSON 字符串数组（接收顺序，每个元素是一条记录的 JSON 文本）
 *   键 "records_index" = JSON 对象 {"<id>": 下标}，按 id 判重。
 */

// ---------- 响应工具 ----------
function jsonResponse(obj, status) {
  return new Response(JSON.stringify(obj), {
    status: status || 200,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}

function jsonError(message, status) {
  return jsonResponse({ ok: false, error: message }, status);
}

// ---------- 鉴权 ----------
// 常量时间比较，避免按字符短路泄露 token。
function safeEqual(a, b) {
  const len = Math.max(a.length, b.length);
  let diff = a.length ^ b.length;
  for (let i = 0; i < len; i++) {
    diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return diff === 0;
}

/** token 校验：未配置 EDGEONE_TOKEN 时放行（本地联调用）；配置后必须常量时间匹配。 */
function checkToken(given, env) {
  const expected = (env && env.EDGEONE_TOKEN) || '';
  if (!expected) return true;
  return safeEqual(given || '', expected);
}

// ---------- KV ----------
const KV_KEY_RECORDS = 'records';
const KV_KEY_INDEX = 'records_index';

function getKv(context) {
  const env = context.env || {};
  let kv = env.afu_kv;
  if (!kv) {
    try {
      // 官方模板的裸全局注入形态（如 my_kv）。
      kv = globalThis.afu_kv;
    } catch (e) {
      kv = null;
    }
  }
  if (!kv || typeof kv.get !== 'function' || typeof kv.put !== 'function') {
    return null;
  }
  return kv;
}

async function loadStore(kv) {
  let list = [];
  let index = {};
  try {
    const rawList = await kv.get(KV_KEY_RECORDS, { type: 'text' });
    if (rawList) list = JSON.parse(rawList);
  } catch (e) {
    list = [];
  }
  try {
    const rawIndex = await kv.get(KV_KEY_INDEX, { type: 'text' });
    if (rawIndex) index = JSON.parse(rawIndex);
  } catch (e) {
    index = {};
  }
  return { list, index };
}

async function saveStore(kv, list, index) {
  await kv.put(KV_KEY_RECORDS, JSON.stringify(list));
  await kv.put(KV_KEY_INDEX, JSON.stringify(index));
}

// ---------- 记录规范化（服务端最小校验，完整校验在 PC 拉取端） ----------
/**
 * 服务端只做三件事，不重写 App 数据：
 *   1. id 强制字符串（契约 C1：App 回读时 j['id'] as String，数字会抛异常被静默跳过）
 *   2. weight_kg 数值校验，null/<=0 拒绝（契约 C2）
 *   3. 其余键原样透传（App 未来新增字段不会丢）
 * 返回 { ok, reason } 或 { ok, record }。
 */
function normalizeRecord(item) {
  if (!item || typeof item !== 'object' || Array.isArray(item)) {
    return { ok: false, reason: 'not_object' };
  }
  if (item.id === undefined || item.id === null || item.id === '') {
    return { ok: false, reason: 'id_missing' };
  }
  const id = String(item.id);
  const w = Number(item.weight_kg);
  if (!isFinite(w) || w <= 0) {
    return { ok: false, reason: 'weight_kg_invalid' };
  }
  const record = Object.assign({}, item, { id });
  return { ok: true, record };
}

// ---------- Handlers ----------
export async function onRequestPost(context) {
  const env = context.env || {};
  const url = new URL(context.request.url);
  const given = url.searchParams.get('token') || '';
  if (!checkToken(given, env)) {
    return jsonError('unauthorized', 401);
  }
  const kv = getKv(context);
  if (!kv) {
    return jsonError('kv_not_bound', 500);
  }

  let body;
  try {
    body = await context.request.json();
  } catch (e) {
    return jsonError('invalid_json', 400);
  }
  const incoming = body && body.records;
  if (!Array.isArray(incoming)) {
    return jsonError('records_missing', 400);
  }
  // 空数组是合法输入：不报错，received 按「已持有」口径算（契约 C3）。
  const store = await loadStore(kv);
  let received = 0;
  let rejected = 0;

  for (const item of incoming) {
    const norm = normalizeRecord(item);
    if (!norm.ok) {
      rejected += 1;
      continue;
    }
    const rec = norm.record;
    const idx = store.index[rec.id];
    if (idx !== undefined && idx >= 0 && idx < store.list.length) {
      // 已持有：覆盖更新（内容以最后一次推送为准），不追加。
      store.list[idx] = JSON.stringify(rec);
      received += 1;
    } else {
      // 新记录：追加。
      store.list.push(JSON.stringify(rec));
      store.index[rec.id] = store.list.length - 1;
      received += 1;
    }
  }

  if (received > 0) {
    await saveStore(kv, store.list, store.index);
  }

  // received 语义（契约 C3）：本次「已接受或已持有」的条数。
  // 空批次时 received=0 是诚实值——App 端 pushRecords 对空列表本来就不会发请求
  // （sync_client.dart:27-30 提前 return 0），正常流程不会触发。
  return jsonResponse({
    received: received,
    total: store.list.length,
    rejected: rejected,
  });
}

export async function onRequestGet(context) {
  const env = context.env || {};
  const url = new URL(context.request.url);
  const given = url.searchParams.get('token') || '';
  if (!checkToken(given, env)) {
    return jsonError('unauthorized', 401);
  }
  const kv = getKv(context);
  if (!kv) {
    return jsonError('kv_not_bound', 500);
  }

  const store = await loadStore(kv);
  const records = [];
  for (const text of store.list) {
    try {
      records.push(JSON.parse(text));
    } catch (e) {
      // 坏行跳过，不影响整体（与 PC 端 JSONL 容错策略一致）。
    }
  }
  return jsonResponse({ records: records, total: records.length });
}

// 其他方法 405。
export function onRequest() {
  return new Response(JSON.stringify({ ok: false, error: 'method_not_allowed' }), {
    status: 405,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}