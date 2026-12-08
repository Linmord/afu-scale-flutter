# 公网云同步 · 数据契约与标记规范

> 适用范围：AFU 体脂秤 Flutter App（`D:\AI work\杂活\afu-flutter`）把测量记录提交到公网云存储后，
> PC 端脚本从公网拉取、落盘、去重、打标记的这一段。
>
> 本文只定义**契约与规范**，不含选型结论（见 `cloud-sync-research.md`）与完整实现。
> 所有字段定义均以源码为准，出处标在每张表里；不凭记忆。

**一句话结论**：App 端 `syncedAt` 是**推送成功之后**才由客户端写回本地的，而首次推送用的那份 JSON 是在写回之前序列化的，
所以云端绝大多数记录的 `syncedAt` 是 `null`；「标记」必须由 PC 端自建状态账本，不能指望云端字段。

---

## 0. 硬约束速览（先看这个）

| # | 约束 | 后果 |
| --- | --- | --- |
| C1 | `id` 必须序列化为 **JSON 字符串** | 写成数字会让 App 的 `j['id'] as String` 抛异常，该条被静默跳过（`sync_client.dart:129-134` 的 try/catch 吞掉） |
| C2 | `weight_kg` 不能是 `null` | `fromJson` 会兜底成 `0`，产生一条体重 0kg 的脏记录 |
| C3 | 推送响应里的 `received` **不得为 0** | App 只在 `received > 0` 时才标记已同步（`measure_page.dart:296`、`main.dart:59`），返回 0 会导致每次启动无限重推 |
| C4 | 同步 URL 必须以 `/records` 结尾 | 连通性测试靠 `RegExp(r'/records$')` 把尾巴换成 `/ping`（`sync_client.dart:65`） |
| C5 | 云端 `syncedAt` **不可信、不可依赖** | 首次推送发生在 `markSynced()` 之前，此时为 `null`；但手动重推已同步记录会带上非 null 值（见 §4.1）。同一个键两种含义 → 标记只能 PC 侧自建 |
| C6 | `time` 无时区，按 Asia/Shanghai 解释 | `DateTime.now().toString().substring(0,19)`（`measure_page.dart:257`），没有偏移量 |

---

## 1. MeasurementRecord 全字段

真源：`lib/core/models.dart:72-128`。

### 1.1 顶层字段

| JSON 键 | Dart 字段 | 类型 | 可空 | 写入点 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `id` | `id` | String | 否 | `measure_page.dart:256`、`pending_page.dart:287` | `DateTime.now().microsecondsSinceEpoch.toString()`，16 位数字字符串 |
| `time` | `time` | String | 否 | `measure_page.dart:257` | `YYYY-MM-DD HH:MM:SS`，**本地时间、无时区**，秒级精度 |
| `unit` | `unit` | String | 否（可为空串） | 测量时的 `p.name` | **是成员/档案名字，不是物理单位**。名字极易误解，见 §1.4 |
| `weight_kg` | `weightKg` | double | 否 | 秤锁定包 | 单位固定 kg。显示单位（kg/lb/斤）只影响 UI，不影响存储 |
| `impedance_1` | `impedance1` | double? | 是 | 锁定包 | 无阻抗（单脚/轻踩）时为 `null` |
| `impedance_2` | `impedance2` | double? | 是 | 锁定包 | 同上 |
| `adcs` | `adcs` | List\<double\>? | 是 | 两条路径语义不同 | **语义不统一**，见 §1.4 |
| `electrode_on` | `electrodeOn` | bool | 否 | 默认 `false` | 双脚闭合回路成立才为 `true` |
| `syncedAt` | `syncedAt` | String? | 是 | `store.dart:223-232` | 推送成功后写 **本地** ISO8601，**无时区偏移**。唯一 camelCase 键 |
| `body_composition` | `bodyComposition` | object? | 是 | `BodyCompositionCalc.estimate` | 无阻抗时为 `null` |
| `profile` | `profile` | object? | 是 | 测量当时档案快照 | 用于事后还原「当时用什么身高/年龄/性别算的」 |

### 1.2 `body_composition` 子结构（17 键，全 snake_case）

真源：`models.dart:57-69`。

| 键 | 类型 | 含义 |
| --- | --- | --- |
| `model` | String | 算法标识，如 `deurenberg_jp_male` / Segal 女性分支。**做分析时必须带上它** |
| `resistance_ohm` | double? | 合成阻抗。男性公式不含阻抗，此值不参与体脂计算但仍落库 |
| `body_fat_percent` | double | 体脂率 % |
| `fat_mass_kg` | double | 脂肪量 kg |
| `fat_free_mass_kg` | double | 去脂体重 kg |
| `muscle_percent` / `muscle_mass_kg` | double | 肌肉率 / 肌肉量 |
| `water_percent` / `water_mass_kg` | double | 水分率 / 水分量 |
| `protein_percent` / `protein_mass_kg` | double | 蛋白质（纯体重换算，信息量为 0） |
| `bone_percent` / `bone_mass_kg` | double | 骨量（同上） |
| `skeletal_muscle_percent` / `skeletal_muscle_mass_kg` | double | 骨骼肌 |
| `subcutaneous_fat_percent` / `subcutaneous_fat_mass_kg` | double | 皮下脂肪 |

### 1.3 `profile` 子结构（5 键，全 camelCase）

真源：`models.dart:25-28`。注意与 `body_composition` 的命名风格**不一致**，别按一个规律套。

| 键 | 类型 | 可空 |
| --- | --- | --- |
| `name` | String | 否 |
| `sex` | String（`male` / `female`） | 否 |
| `age` | int | 否 |
| `heightCm` | double | 否 |
| `weightKg` | double? | 是（档案里可无体重） |

### 1.4 三个必须知道的坑

**坑 1：`unit` 是名字，不是单位。**
字段名叫 `unit`、注释写「所有者名」（`models.dart:75`），实际存的是档案名。落盘映射时不要重命名成 `unit`，也不要反过来在 PC 端当成 kg/lb/斤 去转换。PC 端统一把它当 `owner` 语义处理。

**坑 2：`adcs` 两条写入路径语义不同。**

| 路径 | 值 | 出处 |
| --- | --- | --- |
| 实时测量保存 | 秤推上来的原始 ADC 序列 | `measure_page.dart:262` |
| 历史记录补录 | `[impedance1, impedance2]` 塞进去 | `pending_page.dart:293` |

同一个键，一处是 ADC 数组、一处是两个阻抗值。**PC 端不要拿 `adcs` 做任何计算**，需要阻抗就用 `impedance_1/2`。

**坑 3：`syncedAt` 看着像 ISO8601，其实没有时区。**
Dart 的 `DateTime.now().toIso8601String()` 对本地时间不写 `Z` 也不写 `+08:00`，形如 `2026-12-08T18:32:58.123456`。
不要用通用 ISO8601 解析器直接当 UTC 处理——那会把时间整体推后 8 小时。PC 端解析规则：无偏移量 → 视为 `Asia/Shanghai`。

---

## 2. 落盘格式：JSONL

### 2.1 为什么选 JSONL 而不是 CSV

| 维度 | JSONL | CSV |
| --- | --- | --- |
| 嵌套结构（`body_composition` 17 键 + `profile` 5 键） | 原样嵌套 | 必须展开成 22 列，每加一个指标就破坏表头 |
| 追加写入 | 直接 append 一行，崩溃最多坏最后一行 | 追加安全，但列顺序变更后整文件作废 |
| 可逆性 | 一行 = 一条完整 App 记录，能原样回推给 App | 需要反向拼装，容易丢字段 |
| 中文字段（`unit` 是名字，可能是中文） | 无问题 | 需要引号转义规则 |
| 追加不重写历史 | ✅ | ✅ |

**结论：JSONL。** 现有同项目先例也是 JSONL（`afu-scale-app/server/received.jsonl` 用的就是 App 原始记录 JSON 逐行存）。

CSV 只在一种场景需要：导给 Excel 看。那是**导出**动作，由 JSONL 派生的只读产物，不作为真源。不要在 CSV 上做增量更新。

### 2.2 文件布局

| 文件 | 角色 | 写模式 |
| --- | --- | --- |
| `D:\AI work\杂活\afu-flutter\data\cloud_records.jsonl` | **真源**，所有被接受的记录，一条一行 | 只追加，从不改写 |
| `D:\AI work\杂活\afu-flutter\data\sync_state.json` | **标记账本**，按 `id` 索引的同步状态与哈希 | 全量重写（原子替换） |
| `D:\AI work\杂活\afu-flutter\data\conflicts.jsonl` | 冲突记录，一条一行，人工复核用 | 只追加 |
| `D:\AI work\杂活\afu-flutter\data\last_pull.json` | 拉取游标 | 全量重写 |
| `D:\AI work\杂活\afu-flutter\logs\cloud_pull_YYYYMMDD.log` | 运行日志 | 只追加 |
| `D:\AI work\杂活\afu-flutter\logs\cloud_pull.log` | `RESULT_LOG`：最近一次运行的结果摘要 | 全量重写 |

`data\` 与 `logs\` 目录当前不存在，脚本启动时自行 `mkdir -p`。

`.gitignore` 需排除 `data/` 与 `logs/`：里面是真实体重数据，不进仓库。

### 2.3 行结构

一行 = **App 原始记录的全部键原样保留** + 一个 `_pc` 子对象装 PC 端元数据。

为什么不把 PC 元数据平铺到顶层：`MeasurementRecord.fromJson` 只读它认识的键（`models.dart:95-108`），未知键不报错，所以加键**对 App 是安全的**；但平铺会和未来 App 新增字段撞名。放在 `_pc` 下隔离，撞名概率归零。

```json
{"id":"1795124266651192","time":"2026-12-08 07:12:45","unit":"Alice","weight_kg":55.75,"impedance_1":418.0,"impedance_2":375.0,"adcs":[418.0,375.0],"electrode_on":true,"syncedAt":null,"body_composition":{"model":"segal_female","resistance_ohm":535.28,"body_fat_percent":25.0,"fat_mass_kg":13.9,"fat_free_mass_kg":41.8,"muscle_percent":41.3,"muscle_mass_kg":23.0,"water_percent":63.5,"water_mass_kg":35.4,"protein_percent":5.0,"protein_mass_kg":2.8,"bone_percent":4.5,"bone_mass_kg":2.5,"skeletal_muscle_percent":26.9,"skeletal_muscle_mass_kg":15.0,"subcutaneous_fat_percent":17.9,"subcutaneous_fat_mass_kg":10.0},"profile":{"name":"Alice","sex":"female","age":30,"heightCm":163.0,"weightKg":55.80},"_pc":{"sync_state":"applied","source":"cloud","fetched_at":"2026-12-08T18:40:02+08:00","applied_at":"2026-12-08T18:40:02+08:00","mark":"new","content_hash":"sha256:...","bc_hash":"sha256:...","pull_run":"20261208T184000-3f9a","mark_version":1}}
```

字段说明 `_pc`：

| 键 | 类型 | 含义 |
| --- | --- | --- |
| `sync_state` | enum | `new` / `fetched` / `applied` / `conflict`，见 §4.2 |
| `source` | enum | `cloud`（公网拉取）/ `lan`（局域网推送）/ `manual`（手工补录） |
| `fetched_at` | String | 首次在云端见到的时刻，`+08:00` 带偏移 |
| `applied_at` | String? | 决定落盘的时刻（`applied` 才有值） |
| `mark` | enum | 面向人的标记：`new` / `dup` / `bc_refresh` / `conflict` / `backfilled` |
| `content_hash` | String | 业务字段哈希，见 §3.3 |
| `bc_hash` | String | 仅 `body_composition` 的哈希 |
| `pull_run` | String | 归属哪一次拉取（与日志 `run` 对应） |
| `mark_version` | int | 标记版本，重算/回填时 +1 |

回推给 App 前（`fetchRemote` 那条 GET 出口）必须先剥掉 `_pc`，见 §5.3。

### 2.4 字段映射表（App → 落盘）

落盘字段名与 App 的 JSON 键**完全一致**，不做重命名——这样一条 JSONL 行可以直接喂给 `MeasurementRecord.fromJson` 做回推，不需要维护两套名字。

| App JSON 键 | 落盘字段 | 类型 | 转换 | 备注 |
| --- | --- | --- | --- | --- |
| `id` | `id` | string | 原样，**强制 str** | 去重主键 |
| `time` | `time` | string | 原样 | 补 `time_local_iso` 时可派生成 `2026-12-08T07:12:45+08:00`（存 `_pc` 里，不改原字段） |
| `unit` | `unit` | string | 原样 | 语义 = owner name |
| `weight_kg` | `weight_kg` | number | 四舍五入到 2 位 | `null`/缺失/≤0 → 丢弃该条，`state=rejected`（§4.2） |
| `impedance_1` | `impedance_1` | number? | 原样 | `null` 保留 `null`，不要填 0 |
| `impedance_2` | `impedance_2` | number? | 原样 | 同上 |
| `adcs` | `adcs` | array? | 原样 | 不参与计算，见 §1.4 坑 2 |
| `electrode_on` | `electrode_on` | bool | 原样，缺省 `false` | |
| `syncedAt` | `syncedAt` | string? | 原样保留，但**不用于判重** | 云端值不可信（C5），只作历史痕迹 |
| `body_composition` | `body_composition` | object? | 17 键原样 | `null` 保留 |
| `profile` | `profile` | object? | 5 键原样 | `null` 保留 |

派生字段（只加在 `_pc` 下，不改原字段）：

| PC 派生 | 计算方式 | 用途 |
| --- | --- | --- |
| `_pc.content_hash` | 见 §3.3 | 判断是否重复 |
| `_pc.bc_hash` | 见 §3.3 | 判断是否仅体成分变化 |
| `_pc.mark` | 由状态机给出 | 人看 |
| `_pc.sync_state` | 由状态机给出 | 机器看 |

### 2.5 编码与写入安全

- **编码：UTF-8，无 BOM。** BOM 会让 `json.loads` 的首行报 `Unexpected UTF-8 BOM`。
- **换行：`\n`**（不是 `\r\n`），保证跨平台一致。
- **追加原子性**：JSONL 追加用 `open(..., 'a', encoding='utf-8')` 单次 `write(line + '\n')`。崩溃最多留下半行——读取时忽略无法解析的尾行并记 `warn`，不要整文件放弃。
- **`sync_state.json` 原子替换**：先写 `sync_state.json.tmp`，`os.replace()` 覆盖。避免写到一半断电后账本损坏。
- **排序**：`sync_state.json` 的键按 `id` 字符串排序输出，便于人工 diff。

---

## 3. 去重规则

### 3.1 主键：`id`

`id` 是 App 内的唯一主键，`appendRecord`（`store.dart:140-145`）和 `deleteRecords`（`store.dart:148-152`）都按它去重/删除。

**判重主键 = `id`，比较时按字符串比，不转 int。** 16 位微秒值（约 1.79e15）虽然在 `2^53` 内、双精度不丢位，但一旦哪个环节把 JSON 数字写成科学计数法或浮点，回推给 App 时 `as String` 直接抛异常（C1）。全程字符串最省事。

### 3.2 二级软键：`(unit, time, weight_kg)`

`id` 唯一性有一个真实缺口：**同一条秤上历史被补录两次会得到不同 `id`**。
`pending_page.dart:287` 补录时用 `DateTime.now().microsecondsSinceEpoch` 生成**新** `id`，但 `time` 用的是秤上的原始时间 `it.timeStr`。同一批 pending 若因误操作被导入两次，就会产生两条 `time` 与 `weight_kg` 相同、`id` 不同的记录。

所以：

- **主判重**：`id` 相同 → 同一条记录，走 §4.3 冲突判定。
- **软判重**：`id` 不同但 `(unit, time, weight_kg)` 三元组相同 → 标记为**疑似重复**（`mark: dup`），落盘但打上标记，不静默丢弃。健康数据宁可留痕也不要悄悄吞掉。

三元组不做更宽松的匹配（比如「同一天体重相近」），因为一天内两次真实测量体重相近是完全正常的事，放宽会误伤。

### 3.3 哈希定义

```
BUSINESS_KEYS = ["id","time","unit","weight_kg","impedance_1","impedance_2",
                 "electrode_on","body_composition"]

def business_hash(rec) -> str:
    subset = {k: rec.get(k) for k in BUSINESS_KEYS}
    blob = json.dumps(subset, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"))
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()

def bc_hash(rec) -> str:
    blob = json.dumps(rec.get("body_composition"), sort_keys=True,
                      ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
```

**排除在哈希外的键及理由：**

| 排除 | 理由 |
| --- | --- |
| `syncedAt` | 客户端本地状态，云端值是 `null`/非 `null` 混杂（C5），参与哈希会让同一条记录在重推后误判成「变了」 |
| `adcs` | 两条写入路径语义不同（§1.4 坑 2），值本身不可比 |
| `profile` | 档案改名/改档案会整体重算历史（`store.dart:159-182` 的 `recalcRecordsForProfile`），它变不代表测量数据变 |

`bc_hash` 单独算，是为了把「整条数据变了」和「只有体成分被重算过」区分开——这两件事在冲突处理里走完全不同的分支。

### 3.4 判定流程

```
收到云端记录 r（id 已知 or 未知）
│
├─ id 不在账本 → 新记录
│    ├─ 三元组 (unit,time,weight_kg) 命中已落盘记录 → mark=dup, state=applied（留痕）
│    └─ 未命中 → mark=new, state=applied
│
└─ id 在账本
     ├─ content_hash 相同 → 重复投递，什么都不做（state 不变，日志记 dup_ignored）
     ├─ bc_hash 不同 且 content_hash 相同 → 仅体成分变化 → mark=bc_refresh，覆盖 body_composition
     └─ bc_hash 也不同 → 真冲突 → state=conflict，见 §4.3
```

---

## 4. 「标记」语义

### 4.1 为什么必须在 PC 侧自建标记

这是本文最重要的一条，因为它和直觉相反：

1. `_finalizeSave`（`measure_page.dart:255-267`）创建记录时**不设** `syncedAt`。
2. `_autoPushRecord`（`measure_page.dart:291-296`）推送成功后才 `markSynced({record.id})`。
3. 也就是说，**首次推上去的那份 JSON 里 `syncedAt` 是 `null`**；`markSynced` 之后本地值变了，云端那份不会跟着改。
4. 但手动重推会覆盖这个规律：数据页的批量推送（`data_page.dart:1150-1177`）取的是 `_sel` 选中的记录，
   而候选集合 `filtered`（`data_page.dart:88-107`）**只按时间范围过滤，没有 `syncedAt` 条件**——
   尽管按钮文案叫「全选未同步」（`data_page.dart:208`）。所以已同步的记录能被重新推上去，此时云端那份的 `syncedAt` 是**非 null**。

推论（这才是可直接用的结论）：
- 云端 `syncedAt` 有两种值：首次推送的 `null`、重推的非 `null`。**同一个键两种含义，不能当状态用。**
  用它判断「PC 有没有拉过」——首次推送的记录会永远被判成「没拉过」。
- App 端的 `syncedAt` 只表达「这条推到过云端」，**不表达**「PC 已拉取并落盘」，也不表达「云端是最新版」。
- 所以「PC 端从公网拉取并标记」这个需求，标记状态**只能存在 PC 侧**。本文用 `sync_state.json` 承担。
- 附带风险：手动重推已同步记录会让云端出现同 `id`、内容可能不同的两份历史（若服务是追加而不是覆盖）。
  §3.3 的 `content_hash` 会把这种情况判成 `conflict` 而不是静默覆盖，正是为此。

这也顺带解释了为什么不能用「云端记录数 vs 本地记录数」来算进度：两边语义不同，比了没意义。

> 顺带记一个已确认的 UI 缺陷（不在本次范围内，留给 App 侧处理）：
> 五语言文案 `selectAllUnsynced` 分别写作「未送信を全選択 / 全选未推送 / 全選未推送 / Alle ungesendeten / Select all unsent」
> （`l10n.dart:330,606,882,1158,1434`），但 `filtered` 只按时间窗过滤，没有 `syncedAt` 判断——**文案与行为不符**，用户以为只选了未推送的，实际会把窗口内已推送的也选中。

### 4.2 两层标记

| 层 | 位置 | 给谁看 | 取值 |
| --- | --- | --- | --- |
| **机器标记** `sync_state` | `sync_state.json` | 脚本自己，决定下次做什么 | `new` → `fetched` → `applied` / `conflict` |
| **人的标记** `mark` | `cloud_records.jsonl` 每行的 `_pc.mark` | 用户/后续分析 | `new` / `dup` / `bc_refresh` / `conflict` / `backfilled` |

状态机：

```
        ┌──────────┐  拉取到   ┌───────────┐  校验通过  ┌───────────┐
        │  (无)    │ ────────▶ │  fetched  │ ─────────▶ │  applied  │
        └──────────┘           └───────────┘            └───────────┘
                                    │                        │
                         字段校验失败 │                        │ 同 id 值不同
                                    ▼                        ▼
                              ┌──────────┐             ┌───────────┐
                              │ rejected │             │ conflict  │
                              └──────────┘             └───────────┘
```

- `fetched`：已在云端见到，但还没决定落盘（同一次运行内是过渡态，运行结束前必须收敛）。
- `applied`：已写入 `cloud_records.jsonl`，带 `applied_at`。
- `rejected`：字段校验失败（如 `weight_kg` 缺失/为 0），只记日志与 `sync_state`，不落真源文件。
- `conflict`：见 §4.3，落盘到 `conflicts.jsonl` 而不是真源。

**幂等性要求**：同一批数据连续跑两次，第二次的结果必须是 0 新增、0 冲突、`sync_state.json` 内容不变（除 `last_seen_at` 这类时间戳）。做不到就是标记逻辑有 bug。

### 4.3 冲突处理

冲突定义：**同一 `id`，`content_hash` 不同**（§3.3 已排除 `syncedAt` / `adcs` / `profile`）。

按差异类型分三支：

**A. 仅 `body_composition` 变化（`bc_hash` 不同、其余业务字段相同）**

最常见的情况。根因是 `recalcRecordsForProfile`（`store.dart:159-182`）：用户改了档案的性别/身高/年龄，App 会把该成员所有历史记录按新档案重算体成分。

处理：**接受新值，标记 `bc_refresh`，`mark_version += 1`。**
理由：重算是**有意的数据修正**，不是数据损坏。旧值保留在 `conflicts.jsonl` 里作为审计轨迹即可。
单向规则：只允许「有 → 有」覆盖。若新的 `body_composition` 是 `null`（重算失败或阻抗丢失），保留旧的并记 `warn`，不要用 `null` 抹掉已有体成分。

**B. 体重/阻抗/时间等核心字段变化**

处理：**不做自动合并。** 新记录写 `conflicts.jsonl`，`sync_state.state = conflict`，真源文件保持旧值不动。
理由：`MeasurementRecord` 没有 `updated_at` 字段，`time` 又是**测量时刻**而不是修改时刻——同 `id` 的两份数据在时间上**无法排序**。任何「后到的覆盖先到的」都是瞎猜，健康数据不能瞎猜。
日志同时打 `error` 级，让用户看得见。

**C. 同 `id`，一边有 `body_composition` 一边没有**

处理：**合并**，取有值的那份的 `body_composition`，其余字段取已落盘的那份。
理由：这是推送时机差异（有阻抗的到达早、无阻抗的补录晚之类），不是真冲突，合并后信息量最大。

冲突人工复核的出口：`conflicts.jsonl` 每行带 `existing`（账本里的旧值）与 `incoming`（云端新值）两个完整对象，外加 `reason` 字段（`A`/`B`/`C` 之外给具体描述，如 `weight_kg 55.75 → 56.20`）。用户看这一行就能判断。

---

## 5. PC 端脚本接口契约

### 5.1 拉取端点抽象

选型未定（见 `cloud-sync-research.md`），所以契约定义在**适配器接口**上，而不是绑定某个服务：

```python
class PullSource(Protocol):
    def pull(self, since: str | None) -> list[dict]:
        """返回云端记录原始列表（App 原始 JSON 形状）。
        since 为上次游标（可为 None 表示全量）。
        失败抛 SourceError，不得返回空列表冒充成功。"""
```

**必须满足的形状**（这是契约硬要求，选型时用来筛服务）：

- GET 返回一个 JSON **对象**，记录列表在 `records` 键下：`{"records": [...]}`
  理由：`fetchRemote`（`sync_client.dart:124-126`）只认 `data['records']`。裸数组会让 App 拉取端拿到 0 条。
- 每条元素是 §1.1 那套键的对象。
- 允许额外键（`_pc`、`updated_at`、服务商自己的包装字段），适配器层剥掉即可。

### 5.2 鉴权

| 位置 | 内容 | 约束 |
| --- | --- | --- |
| 请求头 | `Authorization: Bearer $DSH_SECRET_AFU_CLOUD_TOKEN` 或服务商要求的 `X-Master-Key` 等 | **只从环境变量读，不写进脚本、不写进仓库、不打进日志** |
| 日志 | 一律遮蔽成 `Authorization: <redacted>` | 用正则把 token 值替成 `<redacted>` 再落日志 |
| 推送侧（App） | App 当前**没有**设置自定义请求头的入口（`sync_client.dart:37-39` 只发 `Content-Type`） | 若服务靠请求头鉴权，token 只能塞进 URL（`?key=...`）或路径，或由中间层（如 Worker）代持。这条直接影响选型 |

App 侧鉴权能力有限，是选型的重要约束：**支持「URL 里带 key」或「无需鉴权但 URL 不可猜」的服务，落地成本最低。**

### 5.3 输出与回推

| 动作 | 端点 | 请求 | 期望响应 |
| --- | --- | --- | --- |
| 拉取（PC） | 服务商的读端点 | GET | `{"records":[...]}` |
| 推送（App 现有） | 以 `/records` 结尾的 URL | POST `{"records":[...]}` | `{"received": n}`，**n ≥ 1** |
| 回推给 App（可选） | 同一个 `/records` URL 的 GET | GET | `{"records":[...]}`，**必须剥掉 `_pc`** |
| 连通性（App） | 把 `/records` 换成 `/ping` | GET | 任意 2xx |

`received` 的语义要收紧：**返回「服务端已接受或已持有」的条数**，不是「新增」条数。
因为 App 判成功的条件是 `received > 0`（C3），如果返回「本次新增 0 条」就会导致 App 认为失败、每次启动重推、永远清不掉未同步状态。

### 5.4 游标

`last_pull.json`：

```json
{
  "since": "2026-12-08T18:40:02+08:00",
  "last_run": "20261208T184000-3f9a",
  "last_ok": true,
  "total_ids": 128
}
```

两种模式，按服务能力选：

- **有版本/ETag/更新时间**：`since` 用服务端给的游标，增量拉。省流量。
- **没有**：`since` 只做记录，每次全量拉，靠 `id` 去重保证幂等（§4.2 已要求幂等）。体重记录量级极小（一天几条），全量反而更可靠。

**游标失败不前进**：只有整轮拉取成功才更新 `since`，否则保留旧值。避免一次失败跳过一段数据。

### 5.5 日志格式

两个产出，一份给人看，一份给机器看。

**机器日志** `logs/cloud_pull_YYYYMMDD.log`，JSONL：

```json
{"ts":"2026-12-08T18:40:00+08:00","run":"20261208T184000-3f9a","level":"info","event":"pull_start","url":"https://.../records","since":null}
{"ts":"2026-12-08T18:40:01+08:00","run":"...","level":"info","event":"pull_http","status":200,"ms":412,"bytes":18342}
{"ts":"2026-12-08T18:40:01+08:00","run":"...","level":"info","event":"recv","count":128}
{"ts":"2026-12-08T18:40:01+08:00","run":"...","level":"info","event":"rec","id":"1795124266651192","mark":"new","state":"applied"}
{"ts":"2026-12-08T18:40:02+08:00","run":"...","level":"warn","event":"dup","id":"1795124266651192","reason":"same (unit,time,weight_kg)"}
{"ts":"2026-12-08T18:40:02+08:00","run":"...","level":"error","event":"conflict","id":"1795124295411427","reason":"weight_kg 55.75 -> 56.20"}
{"ts":"2026-12-08T18:40:02+08:00","run":"...","level":"info","event":"pull_end","new":3,"dup":1,"bc_refresh":0,"conflict":1,"rejected":0,"ms":1830}
```

固定键：`ts`（带 `+08:00` 偏移）、`run`、`level`（`info`/`warn`/`error`）、`event`。
`event` 取值封闭集合：`pull_start` `pull_http` `recv` `rec` `dup` `conflict` `reject` `pull_end` `error`。

**结果摘要** `logs/cloud_pull.log`（即 `RESULT_LOG`），全量重写，只留最近一次：

```
2026-12-08 18:40:02 +08:00  run=20261208T184000-3f9a  OK
  收到 128 条 | 新增 3 | 疑似重复 1 | 体成分刷新 0 | 冲突 1 | 拒绝 0
  真源累计 131 条 → data/cloud_records.jsonl
  本次冲突 → data/conflicts.jsonl (1 条，需人工复核)
  耗时 1.83s
```

用户日常只看这个文件。

### 5.6 退出码

| 码 | 含义 | 场景 |
| --- | --- | --- |
| 0 | 成功（含「0 新增」） | 正常 |
| 2 | 网络/HTTP 失败 | 超时、非 2xx、DNS 失败 |
| 3 | 鉴权失败 | 401 / 403 |
| 4 | 数据校验失败 | 有记录被 `rejected`（如 `weight_kg` 缺失） |
| 5 | 存在冲突 | 有记录进了 `conflicts.jsonl`，需人工看 |

`5` 不算失败运行（数据已落盘、已标记），但要让调度器能感知「有事要看」。

---

## 6. 对下游选型的硬约束

这几条从上面的契约倒推出来，选型时必须逐条对：

| # | 约束 | 来源 | 不满足的后果 |
| --- | --- | --- | --- |
| D1 | 能被包装成「POST `{records:[...]}` → `{received:n}`」 | App `pushRecords` 契约，且本次不改 Flutter 代码 | 要么换服务，要么必须加中间层（如 Cloudflare Worker） |
| D2 | 能被包装成「GET → `{records:[...]}`」 | `fetchRemote` 只读 `data['records']` | App 拉取端拿到 0 条 |
| D3 | URL 能以 `/records` 结尾 | 连通性测试的 `/records$` → `/ping` 替换 | App 的「测试连接」永远失败，但实际推送可能是好的——极难排查 |
| D4 | 鉴权可放进 URL（query 或 path），或服务本身免鉴权但址不可猜 | App 发不了自定义请求头 | 需要中间层代持 token |
| D5 | 存的是**文档**而不是「键值对里的单值」 | 要装 `{"records":[...]}` 这个对象 | 需要序列化成一整个字符串塞进一个 value，读时要反序列化 |
| D6 | 免费额度够用 | 一天几条，一年约 1000–2000 条；单条含体成分约 900 字节 → 一年约 1–2 MB | 额度按请求次数算而不是按存储算的服务要留意（每条一次 POST） |

**D6 的量化**：按每天 3 次测量、每次 1 条、单条约 900 字节算：
- 存储：3×365×900B ≈ 1.0 MB/年
- 请求：3 次 POST/天 + 1 次 GET/天（PC 拉取）≈ 1460 次/年
- 若服务限额是「1000 次/月」，完全够。

---

## 7. 验收清单

落地后按这个逐条验，每条都能用命令或肉眼验证：

- [ ] `cloud_records.jsonl` 每行能被 `json.loads` 解析；UTF-8 无 BOM；只含 `\n`
- [ ] 每行都有 `id` 且是**字符串**（`grep -c '"id":[0-9]'` 应为 0）
- [ ] 每行 `weight_kg` 非 `null` 且 > 0
- [ ] 每行都有 `_pc.sync_state` 与 `_pc.mark`
- [ ] 同一批数据跑两次：第二次 `new=0 dup_ignored=N conflict=0`，`sync_state.json` 无变化（除时间戳）
- [ ] 故意造一条 `id` 相同、`weight_kg` 不同的数据 → 进 `conflicts.jsonl`，真源不变，退出码 5
- [ ] 故意造一条 `id` 相同、只有 `body_composition` 不同的数据 → 真源被更新，`mark=bc_refresh`，`mark_version` +1
- [ ] 返回给 App 的 `{records:[...]}` 里**没有** `_pc` 键
- [ ] `received` 在「全部已存在」时仍返回 `n ≥ 1`（用 Postman/curl 直接打一次验证）
- [ ] 日志里搜不到 token 原文：`grep -i "bearer\|master-key\|key=" logs/*.log` 只应命中 `<redacted>`
- [ ] `data/` 与 `logs/` 已进 `.gitignore`

---

## 附：与现有局域网同步的关系

现有链路保持不动，公网链路是**并行新增**，不改 `sync_client.dart`：

| | 局域网（现状） | 公网（本次新增） |
| --- | --- | --- |
| 地址 | `http://192.168.1.100:8765/records`（`store.dart:28`） | 待选型 |
| 前提 | 手机与 PC 同一 WiFi，PC 开着接收服务 | 手机能上网即可 |
| 服务端 | `server_receiver.py`（**仓库里不存在**，需从头写） | 云服务 + 可能的中间层 |
| 标记 | App 端 `syncedAt`（可靠） | PC 端 `sync_state.json`（自建，§4.1） |
| 数据形状 | `{records:[...]}` | **相同**，刻意保持一致 |

形状保持一致是刻意的：这样 PC 端落盘逻辑只需要一个适配器接口（§5.1），局域网和公网两条来源走同一套去重与标记，不会分裂成两套代码。
