/**
 * GET /ping —— 连通性测试端点（无鉴权）。
 *
 * 契约 C4：App 的 testConnection 用 RegExp(/records$/) 把推送 URL 尾换成 /ping，
 * 因此本函数必须与 /records 同级。App 的 ping 请求会剥掉 query token
 * （sync_client.dart:67 replace(query:'')），所以 /ping 必须免鉴权放行，
 * 否则「测试连接」永远失败。ping 不暴露任何数据，只做存活探测。
 */

export function onRequestGet() {
  const t0 = Date.now();
  const ms = Date.now() - t0;
  return new Response(JSON.stringify({
    ok: true,
    ms: ms,
    detail: 'pong',
    serverTime: new Date().toISOString(),
  }), {
    status: 200,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}

// 其他方法一律 405，避免被当成数据端点。
export function onRequest() {
  return new Response(JSON.stringify({ ok: false, error: 'method_not_allowed' }), {
    status: 405,
    headers: { 'Content-Type': 'application/json; charset=utf-8' },
  });
}
