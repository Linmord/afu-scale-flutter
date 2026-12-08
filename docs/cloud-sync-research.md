# AFU 体脂秤云同步选型调研（cloud-sync-research）

- 日期：2026-12-08
- 范围：为「App 把体重记录提交到公网免费存储、PC 端脚本从公网拉取并标记」选一个免费（或极低成本）、大陆直连可用的数据服务。本文只做选型与接入契约设计，不改 Flutter 代码、不写实现。
- 关联文档：数据契约与标记规范见 `docs/cloud-sync-contract.md`（小爱负责）。

## 1. 结论

**最终推荐：GitHub Gist（走 api.github.com REST，PAT 鉴权）。备选：JsonStorage（api.jsonstorage.net）。**

一句话理由：

1. 大陆直连有实证——2026-12-08 由大陆居民 IP 实测 `api.github.com` 返回 200、TTFB 645 ms（同一快照里 `github.com` 网页版反而要 1 s 以上，`raw.githubusercontent.com` 大陆基本打不开，所以读改写必须走 api.github.com，不要走 raw/raw 系域名）。
2. 免费额度对我们这个用量（每天 1–3 条记录、读写各几次）近乎无限，且永久免费。
3. 读写都是干净的 HTTP JSON（GET/POST/PATCH），契约能最大程度沿用现有 `sync_client.dart` 的 `{records:[...]}` / `{received:n}` 形态。
4. 自带版本历史与审计，等于免费获得「PC 端拉取后标记」所需的状态追溯能力。

## 2. 候选评估

直连可达性证据来源：

- [China Reachability Index 2026-12-08 快照](https://github.com/lsl17625394467/china-reachability-api/blob/main/INDEX.md)（大陆居民宽带、无 VPN 实测，逐小时更新）
- [GreatFire 域名封锁状态](https://zh.greatfire.org/domain/workers.dev)（workers.dev 全部被屏蔽）
- [GitHub 加速镜像·上海每日实测（2026-12-08）](https://jingxiang.vpnshiyong.com/github)（github.com 首页可达、raw.githubusercontent.com 打不开）
- 官方定价/文档页（见各表）

| 候选 | 大陆直连 | 免费额度 | JSON 能力 | 鉴权 | 结论 |
|---|---|---|---|---|---|
| **GitHub Gist（api.github.com）** | ✅ 实测 200/645ms（2026-12-08）；注意 raw.githubusercontent.com 与 github.com 网页版不稳定，走 api.github.com | 已认证 REST 5000 次/小时/令牌，永久免费；gist 数量无实质限制 | 一个 gist 即一个 JSON 文档，可存 `{records:[...]}`，支持整文档替换与追加 | PAT（classic 勾 `gist` 或 fine-grained） | **推荐** |
| **JsonStorage（api.jsonstorage.net）** | ⚠️ 本机可达（返回 404，说明网络通、仅资源不存在）；大陆直连无实证数据 | 25 个 item、256 请求/天、单项 32KB、**数据只保留 90 天**（免费档） | 纯 JSON 文档存取，GET/POST/PUT/PATCH | 免注册即可用（URL 即凭证），也有 API key | **备选**（90 天保留是硬伤，须本地留副本） |
| JSONBin | ⚠️ 未实测到直接证据，倾向可达但无实证 | **一次性 10,000 次请求**（读写共用，官方 FAQ 明确「credited only for once」，不续供），单档 JSON ≤100KB | 单档 JSON，适合存整个记录数组 | `X-Master-Key` / `X-Access-Key` 头 | 不推荐：一次性配额，PC 端高频拉取会烧穿 |
| npoint.io | ❓ 无公开实测数据，未证实可达 | 未查到公开额度条款 | 单 JSON 文档、有 schema 校验 | 无（URL 即凭证） | 不推荐：定位是「前端原型小 JSON」，官方明言不适合当后端；可达性与条款双不确定 |
| Cloudflare Worker + KV | ❌ workers.dev 整域被屏蔽（GreatFire），大陆手机直连不可用 | 免费档 10 万请求/天 | KV 可存任意 JSON | 自定义 | 不推荐，除非另配大陆可达的自定义域名（成本与复杂度上升） |
| GitHub Pages + Actions | ⚠️ Pages 域名可达性未实测；写入链路（Actions commit→pages 部署）有分钟级延迟 | 免费 | 只能静态托管，**App 无法直接写入**，每次同步要触发一次 Actions | PAT + workflow | 不推荐：写入链路绕，延迟高，冲突面大 |
| Supabase 免费档 | ⚠️ GreatFire 标 supabase.co「部分被屏蔽」；官方 Flutter issue 有中国用户报 RealTime 被墙 | 免费档**项目 7 天无活动自动暂停**（需每周有请求，或升级 Pro 才不暂停）；暂停后 1 年内可恢复 | 真 Postgres + REST（PostgREST），能力最强 | anon/service key（JWT） | 不推荐：对「存一个 JSON」过重，且免费档暂停策略与大陆可达性双重不确定 |

补充说明：

- GitHub Gist 的可达性是「实测可用但非官方承诺」：GFW 对 github 系域名的干扰随时间、地区、运营商波动，index 也注明「results vary by ISP, city and time of day」。因此 App 侧必须保留失败降级（见 §3.5）。
- JsonStorage 免费档数据保留 90 天（90 天未访问/未更新会被清理），所以它只能当「中转/备份」，不能当唯一数据源；这也是把它放备选的原因。
- 所有海外免费服务都不承诺 SLA；本方案的数据主权设计是「手机本地 store 永远是第一数据源，云端只是转发副本」，任何云端服务失效都不丢数据。

## 3. 推荐方案接入契约（GitHub Gist）

### 3.1 端点 URL 形态

| 操作 | 方法与端点 | 说明 |
|---|---|---|
| 连通性测试（ping） | `GET https://api.github.com/rate_limit` | 无需鉴权即可用，返回 200 即服务可达；替代局域网版 `GET /ping` |
| 拉取（App 或 PC） | `GET https://api.github.com/gists/<GIST_ID>` | 带 PAT 时返回私有 gist；不带 token 时仅公开 gist 可读 |
| 推送（App） | `PATCH https://api.github.com/gists/<GIST_ID>` | body 只含要改的字段，见 3.3 |
| 初始创建 | `POST https://api.github.com/gists` | 一次性，创建 secret gist |

### 3.2 鉴权

- 用 GitHub Personal Access Token：classic token 勾选 `gist` 权限即可（最小权限），或 fine-grained token 仅授该 gist 的读写。
- 请求头：`Authorization: Bearer <PAT>`、`Accept: application/vnd.github+json`。
- Token 获取：GitHub → Settings → Developer settings → Personal access tokens 生成；用户（爱月）已有 GitHub 账号与使用习惯（GitHub Actions 背景），无新增成本。
- 存放位置：PAT 不进仓库、不进 APK 明文配置以外的分发渠道；App 端存 SharedPreferences（与现有同步 URL 同一配置页），PC 端脚本读环境变量或本地配置文件。**对外分享 APK/仓库前必须确认 token 未泄露**（与证件脱敏同一纪律）。
- 未认证限额 60 次/小时/IP，认证后 5000 次/小时/令牌——本方案两端都带 token，不受 60 限制约束。

### 3.3 请求体结构（沿用现有契约）

gist 内容文件固定命名 `afu-records.json`，内容为：

```json
{
  "version": 1,
  "updated_at": "2026-12-08T18:00:00+08:00",
  "records": [ { "id": "...", "...": "MeasurementRecord.toJson() 全字段" } ]
}
```

App 推送（PATCH）时只替换该文件内容，body 形如：

```json
{
  "files": {
    "afu-records.json": { "content": "{\"version\":1,\"updated_at\":\"...\",\"records\":[...]}" }
  }
}
```

- 合并策略（App 侧实现）：先 GET 拉现有 records → 按 `id` 去重合并（本地新增 + 云端已有）→ 整体 PATCH 回写。记录量级（每天 1–3 条）下整文档替换最简单可靠，gist 自带版本历史兜底。
- 返回处理：GitHub 返回 200（更新后的 gist 对象）。**没有现成的 `{received:n}` 字段**——App 侧把「HTTP 2xx」视为成功并在本地记 `received = 本次提交条数`；若小爱的契约文档坚持响应体必须有 `{received:n}`，由 PC 端脚本在拉取侧补记，不改 GitHub 行为。
- 单 gist 文件上限 1GB，记录文本体量（每条 <1KB）远够用；若未来记录数过万，可按月分片 gist（本期不做）。

### 3.4 PC 端拉取方案

**直接 HTTP GET 即可，不需要服务端中转。**

- 脚本流程：`GET https://api.github.com/gists/<GIST_ID>`（带 PAT）→ 取 `files["afu-records.json"].content` → 解析 records → 按小爱契约落盘/标记 → 输出 RESULT_LOG。
- 大陆 PC 直连 api.github.com 与手机侧同条件（实测可用）；万一某网络环境被干扰，脚本可走系统代理（requests 的 proxies 参数）作为逃生通道，属脚本侧可选项，不进 App 契约。
- 拉取频率建议 ≤1 次/10 分钟，远低于任何限额。

### 3.5 失败与降级

- App 推送失败（超时/非 2xx/异常）：沿用现有 `pushRecords` 返回 0 的语义，本地记录保持未同步状态，下次再推；不弹死错，只写 DebugLog。
- 云端数据损坏：gist 版本历史可回滚（Web 端 Gists → 版本），PC 端落盘文件另存一份（小爱契约负责）。
- 手机无网/无 token：功能入口置灰并提示，与现有「未配置地址」处理一致。

## 3A. 补充：腾讯系选项核查（爱月 2026-12-08 询问「仿 Cloudflare 的服务」）

她记的产品应该是 **腾讯云 EdgeOne Makers**（腾讯的 Cloudflare 仿品，原 Pages 能力并入 Makers，官方文档里就有「从 Cloudflare Pages 迁移」指南）。核查结论：**能用，且直连优势明显，但按现有 App 契约接入要改代码，故列为主推荐的对照项而非直接替换。**

| 项 | 情况 |
|---|---|
| 产品 | EdgeOne Makers（edgeone.ai / 腾讯云控制台），免费个人版长期有效 |
| 免费额度 | Edge Functions 300 万次/月、Cloud Functions（Node/Python/Go）100 万次/月、KV 1GB（单值 1MB）、Blob 1GB、40 个项目；额度超出优先保障不立即断服（[官方配额页](https://makers.edgeone.link/document/limits-and-quotas)） |
| 大陆直连 | 腾讯国内节点，天然直连，无需任何绕行——这是它对 GitHub 方案的最大优势 |
| 能力匹配 | KV/Cloud Functions 完全能存 `{records:[...]}`，还能在函数里自己实现 `POST /records → {received:n}` 与 `/ping`，即**完美满足小爱契约的三条硬限制**（免自定义 header 鉴权、URL 以 `/records` 结尾、received 语义自控） |
| 代价 | ① 要自己写并维护一个云函数（多一个代码资产）；② 默认 `*.edgeone.app` 域名的大陆可达性未实测，稳妥做法是绑一个自己的域名；③ 免费额度「商业化后可能调整」，长期确定性略低于 GitHub；④ App 端 sync_client 的 URL/响应解析要按新端点适配（契约文档本来就要为鉴权改，改动量可控） |
| 同类腾讯备选 | 腾讯云函数 SCF：免费额度政策近年收紧（按量付费为主），且要自己管 API 网关/触发器，不如 Makers 顺手，不展开 |

**建议**：如果爱月更在意「大陆永远直连、不依赖 GitHub 可达性」，EdgeOne Makers 是更稳的底座，愿意多写一个云函数就选它；如果想零额外代码、今天就跑通，选 GitHub Gist。两者契约形态一致（JSON 文档整存整取），后续互换成本低。待拍板。

## 4. 待用户拍板/补充

1. **GitHub 账号与 PAT**：需要爱月本人提供一个 classic PAT（勾 `gist` 权限）或确认用现有 token；这是唯一需要用户动手的环节。
2. 若她不想用 GitHub token，备选 JsonStorage 可做到「零注册」，但数据只保 90 天、大陆直连未实证，需接受这两个条件。
3. 本文档只定契约；Flutter 侧改动（新增 cloud sync client）与 PC 端脚本（拉取+标记）分别按小爱的 `cloud-sync-contract.md` 落地，属下一步实现任务，不在本文范围。

## 附：证据清单

| 事实 | 来源 |
|---|---|
| api.github.com 大陆直连 200/645ms（2026-12-08） | [China Reachability INDEX](https://github.com/lsl17625394467/china-reachability-api/blob/main/INDEX.md) |
| raw.githubusercontent.com 大陆打不开、github.com 首页勉强可达（上海实测 2026-12-08） | [GitHub 加速镜像入口](https://jingxiang.vpnshiyong.com/github) |
| workers.dev 全部被屏蔽 | [GreatFire](https://zh.greatfire.org/domain/workers.dev) |
| JSONBin 免费档 10,000 次请求一次性、不续供、≤100KB | [JSONBin Pricing](https://jsonbin.io/pricing) 与其 FAQ |
| JsonStorage 免费档 25 items / 256 请求每天 / 32KB / 90 天保留 | [JsonStorage 官网](https://www.jsonstorage.net/) |
| Supabase 免费项目 7 天不活动自动暂停、1 年恢复窗口 | [Supabase 官方文档·Project Pausing](https://supabase.com/docs/guides/platform/free-project-pausing) |
| supabase.co 部分被屏蔽 | [GreatFire](https://zh.greatfire.org/domain/supabase.co) |
| npoint 定位非后端、额度条款不公开 | [npoint.io](https://www.npoint.io/) 首页声明 |
| 现有局域网契约（POST records / GET /ping / 8s 超时） | `lib/sync/sync_client.dart`（本仓库） |
