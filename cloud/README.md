# AFU 体脂秤公网同步 · EdgeOne Makers 部署文档

把体脂秤数据推到公网，PC 端脚本从公网拉取。本目录是服务端，跑在腾讯 EdgeOne Makers 上：
两个 Edge Functions（`/records`、`/ping`）+ 一个 KV 命名空间存数据。

- 契约：`../docs/cloud-sync-contract.md`（本服务端严格按 C1–C4 实现）
- App 端：`../lib/sync/sync_client.dart`（推送 URL 以 `/records` 结尾，token 拼在 URL query）
- PC 端：`../tools/cloud_pull.py`（从 `GET /records` 拉取，本地 `sync_state.json` 记「已拉取」）

## 文件清单

```
cloud/
├── edge-functions/
│   ├── records.js        # GET /records（拉取）、POST /records（接收）
│   └── ping.js           # GET /ping（连通性测试，免鉴权）
├── tests/
│   └── local-harness.mjs # 本地自测（模拟 EdgeOne 运行时，不联网）
├── edgeone.json          # 项目配置（零构建，仅声明名称）
└── package.json          # type:module + npm test
```

## 接口约定

| 方法 | 路径 | 鉴权 | 返回 |
|------|------|------|------|
| POST | `/records?token=*** | URL query token | `{"received": n, "total": N, "rejected": r}` |
| GET | `/records?token=*** | URL query token | `{"records": [...], "total": N}` |
| GET | `/ping` | 无（App 的 ping 会剥掉 token） | `{"ok": true, "ms": 0, "detail": "pong", "serverTime": ...}` |

**`received` 语义（契约 C3，最关键的一条）**：本次「已接受或已持有」的条数。
重复推送同一条记录（相同 `id`）时，服务端不追加、只更新内容，但 `received` 照常计数。
App 端 `sync_client.dart` 只在 `received > 0` 时才标记「已同步」，所以这个计数只要有一条进库就必须 ≥ 1，否则 App 每次启动都重推。只有 body 非法或全部被校验拒绝时才返回 0。

**去重**：按 `id` 字符串（契约 C1）。`id` 会被服务端强制转成字符串——App 回读时 `j['id'] as String`，数字会抛异常被静默跳过。

**`weight_kg` 校验**：非 null 且 > 0 才接收（契约 C2），其余字段原样透传，不重写。

## KV 存储结构

绑定命名空间时把**运行时变量名设为 `afu_kv`**（代码同时兼容 `context.env.afu_kv` 和裸全局 `afu_kv` 两种注入形态）。

| 键 | 内容 |
|----|------|
| `records` | JSON 字符串数组，每个元素是一条记录的 JSON 文本（按接收顺序） |
| `records_index` | JSON 对象 `{"<id>": 下标}`，按 `id` 判重 |

单条记录含体成分约 900 B，KV 免费额度 1 GB ≈ 可存百万条（契约 D6），量级远超需求。

## 部署步骤（需登录腾讯云，本人操作）

> 本机没有 EdgeOne 登录态，CLI 未安装；以下全部走控制台，一次登录完成。
> 控制台入口：https://console.tencentcloud.com/edgeone/makers

### 第 1 步 · 创建项目

1. 登录 EdgeOne Makers 控制台（用你的腾讯云账号；如提示实名/企业认证，按页面指引完成）。
2. 创建项目 → 选「直接上传」（本目录没有构建步骤，直接传静态 + 函数）。
3. 项目名建议 `afu-scale-sync`。
4. 上传 `cloud/` 目录内容（或把整个 `cloud/` 关联到 Git 仓库后导入）。

### 第 2 步 · 开通 KV 并绑定

1. 控制台左侧「存储 → KV」，点「立即申请」开通账户（人工审核，通常较快）。
2. 「创建命名空间」，名称随意（如 `afu-records`）。
3. 进命名空间详情 → 「关联项目」→ 绑定刚建的项目。
4. **绑定时把运行时变量名填 `afu_kv`**（代码里靠这个名字找 KV；填别的名字会返回 `kv_not_bound`）。

### 第 3 步 · 配置 token

1. 项目详情 → 「环境变量」。
2. 新增：`EDGEONE_TOKEN` = 一个随机长字符串（建议 32 位以上，用密码管理器生成）。
3. 这个值就是 App 和 PC 脚本 URL 里 `?token=*** token 时，`/records` 会返回 401。
4. `/ping` 不校验 token（App 的连通性测试会剥掉 query，带鉴权会永远失败）。

### 第 4 步 · 部署

- 控制台项目页点「部署」，或本地装 CLI：`npm install -g edgeone` → `edgeone login` → `edgeone makers link` → `edgeone makers deploy`。
- 部署完成后项目会有一个默认域名。**注意**：官方模板的默认预览域名是 `*.edgeone.run`（如 `functions-kv.edgeone.run`），不是 `*.edgeone.app`；你项目的默认域名以控制台项目页显示的为准。

### 第 5 步 · 验证（curl）

```powershell
$base = "https://<你的项目域名>"
$token = "<你配置的 EDGEONE_TOKEN>"

# 1. ping（免鉴权）
curl.exe "$base/ping"

# 2. 推一条记录（App 的形态：POST {records:[...]}）
curl.exe -X POST "$base/records?token=*** -H "Content-Type: application/json" `
  -d '{\"records\":[{\"id\":\"test-001\",\"time\":\"2026-12-08T10:00:00Z\",\"unit\":\"kg\",\"weight_kg\":60.5}]}'

# 3. 重复推同一条 → received 应仍为 1（已持有也计数）
curl.exe -X POST "$base/records?token=*** -H "Content-Type: application/json" `
  -d '{\"records\":[{\"id\":\"test-001\",\"time\":\"2026-12-08T10:00:00Z\",\"unit\":\"kg\",\"weight_kg\":60.5}]}'

# 4. 拉取
curl.exe "$base/records?token=***"

# 5. 不带 token → 应 401
curl.exe "$base/records"
```

预期：第 2、3 步 `received` 都是 1；第 4 步返回的 `records` 里只有一条 `test-001`；第 5 步 401。

### 第 6 步 · App / PC 端接入

- App 设置页的推送 URL 填：`https://<你的项目域名>/records?token=***`
  - **必须以 `/records` 结尾**（契约 C4）——App 的「测试连接」用 `/records$`→`/ping` 替换来探测，不以 `/records` 结尾会一直失败。
- PC 端 `tools/cloud_pull.py` 的拉取 URL 同样填这个地址（带 token）。

## 域名与备案（重要，先说清楚）

- **默认域名**：项目部署后平台给一个默认域名，可达性未实测（见下方「实测记录」）。如果默认域名在你的网络环境不通，就要绑自己的域名。
- **自定义域名**：项目加速区域选「中国大陆可用区」或「全球可用区（含中国大陆）」时，**绑定的域名必须先在工信部完成 ICP 备案**；纯海外区不需要备案，但大陆访问走海外节点，速度看链路。
- 绑域名步骤：项目详情 →「域名管理」→「添加自定义域名」→ 按指引在域名注册商加解析记录（校验归属 + CNAME）→ 申请免费证书。
- 结论：**如果你没有已备案的域名，先用默认域名跑通；默认域名不通再考虑备案域名或换海外区。**

## 本地自测（不联网，随时可跑）

```powershell
cd "D:\AI work\杂活\afu-flutter\cloud"
node tests/local-harness.mjs
# 或 npm test
```

覆盖 9 项：token 鉴权、未配置 token 放行、received 新增/已持有/混合、全部拒绝返回 0、GET 返回结构、坏 JSON 400、空数组 received 0、KV 未绑定 500、裸全局 KV 兼容、ping 免鉴权。

## 实测记录

- 2026-12-08：本地 harness 9 项全过（模拟 EdgeOne 运行时，mock KV）。
- 官方模板域名可达性参照：`https://functions-kv.edgeone.run`（EdgeOne 官方 KV 示例）实测返回 404 NOT_FOUND——该模板预览已下线，**不能**拿它当「默认域名大陆可达」的证据。你项目的默认域名可达性需部署后在大陆网络环境实测。
- 你的项目默认域名在 `*.edgeone.run` 或 `*.edgeone.app` 的可达性，**需部署后在大陆网络环境实测**；不通则走「自定义域名 + 备案」或「海外区」。

## 已知边界（如实标注）

- KV 是最终一致性：写入后同节点立即可读，其他节点旧缓存最长 60 秒。对「推一条、几秒后拉」的场景无影响；连续快速推多条再立刻拉，可能短暂读不到最新一条，属正常。
- 单请求 body 上限 1 MB（Edge Functions 限制）。单条记录约 900 B，一次推 1000 条约 900 KB，接近上限；App 正常一次推几条到几十条，不会触发。
- 函数 CPU 时间片 200 ms/次，不含 I/O 等待。当前逻辑（读 KV → 判重 → 写 KV）远低于此。
- `adcs` 字段语义不统一（实时是原始 ADC 序列，补录塞的是阻抗对），服务端原样透传不解析，PC 端也不拿它计算——这是契约里已知的坑，不是本服务端的 bug。