---
name: ts-data-add-pandastock-api
description: 把一个 PandaStock（pandastock.cn / docs/pandastock_local.html）接口接入 ts_data 的完整流程。适用于新增、改名、重排、修正 ps_* 接口，以及配套的 ts_ps_* ClickHouse 表、菜单、sys_interface_meta、api_infos.json、自动抓取与文档链接。触发词：接入 PandaStock 接口、新增 ps_ 接口、加 pstock 接口、pandastock 数据落库、ts_ps_ 表、接口改名 ps_、自定义菜单加接口、接口链接打不开、fill_ps_doc_urls、pstock_service 加接口。
---

# PandaStock 接口接入 ts_data

适用仓库：`D:/workspace/ts_data`（FastAPI + Vue3 + ClickHouse）。PandaStock 是独立垂直数据域，走 NATS 主题请求，物理表 `ts_ps_*`，接口名 `ps_*`，对 tushare 通用管线零侵入。

## 铁律（先读，违反会静默出错或白干）

1. **命名**：文档函数 `get_ch_xxx` / `subscribe_ch_xxx` → 接口 `ps_xxx`（去前缀）。get 与 subscribe 撞名时 get 用 `ps_xxx`，订阅版用 `ps_xxx_sub`。物理表 = `ts_` + 接口名。映射与撞名表见 [naming-mapping.md](references/naming-mapping.md)。
2. **`code` 一律转 `ts_code`**：6 位裸码按 0/3→SZ、6→SH、8/4/920→BJ 补后缀；已有后缀原样（**板块/指数代码如 `880502.SH`/`881071.SH` 自带后缀，原样保留，别当股票裸码**）。用 `pstock_service.to_ts_code()`，SQL 迁移用 `multiIf(...)`（见 schema-rules）。判定列类型只能用 `is_numeric_dtype`（项目开了 pandas `future.infer_string`，字符串列 dtype 是 `str` 不是 `object`）。
3. **ReplacingMergeTree 去重键 = 完整 ORDER BY**。快照类无时间字段必须加 `insert_time DateTime64(3) DEFAULT now()` 进排序键，否则盘中多轮被去重成一条；分时类排序键必须包含 `time`；无 `ts_code` 的字段（如千档的 buy/sell）不能进 code 列。**入库时间 insert_time**：所有**实时**表都要有该列，非实时表不加——这条是「新接口必做项」，5 个落点见下节清单，缺任何一个都会导致「入库时间」消失或前端看不到。
4. **`sys_interface_meta.interface_name` 与 `sys_interface_menus.name` 是排序键**：改名不能 `ALTER UPDATE`（报 Code 500），必须「读旧行 → INSERT 新行 → DELETE 旧行」，且 mutation 要 `SETTINGS mutations_sync=2`。
5. **菜单 anchor_path 存完整中文显示路径**（`menu_path + "/" + config.title`），不是接口名；接口按 `docs/pandastock_local.html` 的 `__apis_data__` 分组顺序链式 `after` 排列。
6. **环境**：本机有代理 7890，curl 本机端口必须 `--noproxy '*'`。**绝不手动起停服务、不整仓 git stash、不擅自 commit/push**。后端 9001 当前无 `--reload`（改动需老板重启才生效）；前端 dev 在 10001（vite，`public/` 改动即时生效）。⚠️ **新增订阅通道（`panda_subscriber._CHANNELS`）必须重启 9001 才真正推送落库**——代码/表就绪不等于生效，重启前新表 0 行是正常的；可用 `GET /api/pstock/subscriber/status` 看 `channels` 是否含新表验证。
7. **前端菜单是手写的 `frontend/src/router/modules/pstock.ts`**：`gen_routes.py` 只生成 `tushare.ts`，**不会**生成 PandaStock 菜单。后端 `sys_interface_menus` + `api_infos.json` 只让接口「存在」，要让它在「其他数据 > PandaStock」里**可见且能查询/拉取**，必须手动在 pstock.ts 加三级分组（按文档 `__apis_data__` 的 group name）+ 接口菜单项（`meta.interface = ps_xxx`，组件 `product/pandastock/interface.vue`）。分组名先查是否已存在，存在就复用、不存在才新建。前端改完只跑 `vue-tsc --noEmit`，**不 build**。
8. **`api_infos.json` 的 `outputs` 必须与 CH 真实表结构一致**——它是「接口信息 → 输出参数」的**唯一数据源**（`interface_outputs.get_interface_outputs`），也是批量下载的 fields、完整性检查、主键探测的依据。改了表结构（`code→ts_code`、加 `trade_date`/`trade_time`/`insert_time`、千档展平 `lv_*`、订阅表全字段化）**必须同步 outputs**，否则前端输出参数展示旧字段（且 `insert_time` 不出现）。用 `scripts/sync_ps_outputs.py`（以 CH 列为准重建，保留旧中文描述）。⚠️ 该模块有**进程内缓存** `_outputs_cache`：改完 json 后要么跑 `POST /api/sync/generate-configs`（已挂 `reload_outputs_cache()`），要么重启 9001，否则前端看不到更新。
9. **接口主键必须逐列等于表的 ORDER BY**（老板 2026-11-18 口径）。主键在**两处**，都要对：
   - `assets/api_infos.json` 的 `unique_keys`（增量 upsert / 去重 / 上游比对用）；
   - `sys_interface_meta.order_by`（接口信息页、迁移工具用）。
   `primary_keys` 字段**已废弃**（`get_primary_keys()` 恒返回 None），不用管。
   权威源永远取 `system.tables.sorting_key`，别手写。对齐手法见下节「主键与排序键漂移」。

## 新增实时接口：insert_time 五个落点（缺一个就丢「入库时间」）

**判定（老板 2026-11-18 口径，别自己想当然）**：

1. 接口标题 / 文档名**含「实时」二字** → **直接加**，不用问。
2. **不含「实时」→ 不能凭 mode 自动定**（`ps_stock` 股票列表、`ps_stock_ddx_history` 历史大单在 registry 里都标 `snapshot`，但都不是实时；反过来「个股资金流」「个股分时图」「个股千档数据」「Level2 全市场逐笔成交（订阅）」这些真实时接口标题里没有「实时」）。按证据分两路：
   - **像实时**（`mode=snapshot/subscriber` + 表里有行情时刻列 `trade_time`/`time` + 每次拉取返回当前时点）→ **必须先用 `AskUserQuestion` 问老板**，给出推荐结论和理由，老板确认后才加；
   - **明确非实时**（按日回补、全量覆盖的列表/维度表，如股票列表、历史大单、历史分笔）→ **不加**，登记 `_NO_INSERT_TIME_TABLES`，不用打扰老板。
3. 代码层兜底：`pstock_service._should_ensure_insert_time()` 对「标题含实时」强制加（无视排除名单），其余按名单 —— 所以就算误把实时接口登记进名单也不会真漏加，`verify_ps_onboarding.py` 会报「口径矛盾」逼你改回来。
4. 存量 28 张实时表已全部有列（含 11 个标题不含「实时」的：资金流/分时/千档/逐笔等），规则只约束**新增**接口，别回头去回退。

| # | 落点 | 位置 | 动作 |
|---|---|---|---|
| 1 | 建表 DDL（拉取型） | `panda_client.PSTOCK_REGISTRY[...]["ddl"]` | 列定义末尾加 `insert_time DateTime64(3) DEFAULT now()` |
| 2 | 建表 DDL（订阅型） | `panda_subscriber._CHANNELS[...]["ddl"]` | 同上 |
| 3 | 动态建表兜底 | `pstock_service._should_ensure_insert_time()` / `_ensure_insert_time_column()` | 自动执行；标题含「实时」强制加（无视名单），非实时须登记 `_NO_INSERT_TIME_TABLES` 才会跳过 |
| 4 | 输出参数 | `assets/api_infos.json` 的 `outputs`（跑 `scripts/sync_ps_outputs.py`） | 表有列就必须进 outputs（desc「入库时间」），否则「接口信息 → 输出参数」看不到 |
| 5 | 校验 | `scripts/verify_ps_onboarding.py` | 已内置：实时表缺列直接 FAIL；非实时表若忘了登记白名单，也会被报出来 |

要点：

- **新数据无需改 service**：`insert_df` / 订阅 INSERT 都不显式写该列 → CH 走 `DEFAULT now()` 自动填。
- **唯一例外** `_SNAPSHOT_WITH_INSERT_TIME`（响应无精确时间列的快照大包：l2_data_cur_real / ddx_data_cur_real / ea_dde / dark_rank）：service 注入 `pd.Timestamp.now()` 并把它**放进排序键**，否则盘中多轮快照会被去重成一条。千档（thousand_level_order）走专用 `_insert_thousand_level()`，同样把 insert_time 放排序键。
- 反之，已有 `trade_time` 在排序键的实时表把 insert_time 当**普通审计列**，别塞进排序键——那要重建千万级大表，且改变去重语义。
- 只有「接入的表里已有历史数据」时才需要跑 `scripts/add_ps_insert_time.py`（ADD COLUMN + 按数据时间回填）；全新表建表带列即可，无需回填。

## 主键与排序键漂移：三层必须一致

校验 `ps_stock_*` 时发现 **22/31 张表的接口主键与表 ORDER BY 不一致**，根因都是历史 `code→ts_code` 改名和加 `insert_time` 后只改了表、没改元数据。规则：**表 ORDER BY 是唯一权威**，另两处必须逐列相同（顺序也算）。

| 层 | 位置 | 怎么改 |
|---|---|---|
| ① 表（权威） | `system.tables.sorting_key` | 排序键错就重建表（CK 不能 `MODIFY ORDER BY`，Code 36） |
| ② 元数据 | `sys_interface_meta.order_by` | `ALTER TABLE ... UPDATE order_by=['a','b'] ... SETTINGS mutations_sync=2` |
| ③ 接口定义 | `api_infos.json` 的 `unique_keys` | **别手改**，改完 ② 后调 `POST /api/meta/sync-unique-keys-to-api-infos` 自动写并刷缓存 |

⚠️ **改完 ② 直接调 sync 会返回 `updated_count: 0`**：`list_all_meta()` 走进程内 `_meta_cache`，SQL 直改 CH 不会失效。先随便调一次会 `invalidate_meta_cache()` 的接口（如 `POST /api/meta/<任一接口>` 传它当前正确的 order_by，无副作用）刷缓存，再调 sync。

⚠️ **排序键不能只有 `ts_code` 而表里有明细维度**：`ts_ps_stock_minute_real` 曾因 `ORDER BY (ts_code)`（时间列叫 `date_time`，动态建表不认）把同股票所有分钟去重成一条（实测 241 行 / 240 只股票）；`ts_ps_stock_price_summarize` 同因只剩 2 行。动态建表的时间列候选是 `trade_time/trade_date/time/date_time/insert_time`，超出这个集合的必须写**显式 `ddl`**。自检：`count() / uniqExact(ts_code)` 接近 1 且有明细列 → 排序键太窄。

`scripts/verify_ps_onboarding.py` 已内置三重检查：② ≠ 表、③ ≠ 表、以及「排序键只有 ts_code 但含 date_time/price 等明细列」都会 FAIL。

## 决策树：先判断新接口属于哪一类

| 类型 | 数据来源 | 接入层 | mode | insert_time | 例子 |
|---|---|---|---|---|---|
| **快照/实时拉取** | NATS 请求一次拿回 | `PSTOCK_REGISTRY` + `pstock_service.fetch_and_store` | `snapshot` | ✅ 必须 | `ps_l2_data_cur_real`、`ps_concept_real` |
| **历史回补** | 同上，按日期回补 | 同上 | `dated`（部分历史接口仍标成 `snapshot`，如历史大单） | ❌ 不加（登记 `_NO_INSERT_TIME_TABLES`） | `ps_stock_transaction_history`、`ps_stock_ddx_history` |
| **订阅常驻** | NATS 订阅通道实时推送 | `panda_subscriber.py` 专项配置 | `subscriber` | ✅ 必须 | `ps_stock_real_sub`、`ps_l2_transaction_all` |

⚠️ 这张表只解决「用哪套接入层」，**不能当 insert_time 的判定依据**（`snapshot` 里既有实时行情也有股票列表/历史大单）。insert_time 按上节第 1~2 条判定：标题含「实时」直接加，不含则收集证据后问老板。

**同组接口成对接入**：文档里常同时有 `get_ch_xxx`（request）+ `subscribe_ch_concept_real`（subscribe）两个函数，字段完全相同。按铁律 1：get 版占 `ps_xxx`，订阅版占 `ps_xxx_sub`，两套表都要建（如概念/行业板块实时行情）。get 版走 registry snapshot，订阅版走 `panda_subscriber`；`fill_ps_doc_urls.py` 的 `OVERRIDES` 要各加一条（见步骤 8）。

## 主流程（新增一个拉取型接口）

按顺序执行，每步的完整代码模板与坑见链接文档。

1. **查文档定名**：在 `docs/pandastock_local.html` 的 `__apis_data__` 找到函数，取 `function`/`topic`/`params`/`returns.shape`/分组顺序。按 [naming-mapping.md](references/naming-mapping.md) 定 `ps_` 接口名、物理表名、是否撞名。
2. **注册接口**：在 `backend/app/services/panda_client.py` 的 `PSTOCK_REGISTRY` 加一条（`title`/`subject`/`mode`/`params`，特殊表加显式 `ddl`）。**实时接口的显式 `ddl` 末尾必须带 `insert_time DateTime64(3) DEFAULT now()`**（落点 1）。详见 [steps-detail.md](references/steps-detail.md)。
3. **表结构（含 insert_time）**：确定列、`ts_code` 转换、`trade_date`/`trade_time`、ORDER BY、PARTITION。**先按上节判定要不要 insert_time（标题含「实时」→ 加；不含 → 像实时先问老板）**，加则按「五个落点」逐项落，不加则登记 `_NO_INSERT_TIME_TABLES`，否则表里会缺「入库时间」或多出不该有的列。按 [schema-rules.md](references/schema-rules.md) 建表或写显式 DDL；改老表走 `_new` 表迁移（CK 排序键列无法 RENAME，Code 524）。**建完表立刻把 `sys_interface_meta.order_by` 与 `api_infos.unique_keys` 对齐到这条 ORDER BY**（见「主键与排序键漂移」）——历史上有 22 张表因为只改表不改元数据而主键残留 `code`。
4. **服务层钩子**：在 `pstock_service.py` 按接口语义补 `_apply_interface_fixes` / 集合常量（`_SNAPSHOT_WITH_INSERT_TIME`、`_NO_INSERT_TIME_TABLES`、`_TODAY_TRADE_DATE_INTERFACES`、`_TIME_AS_SORTKEY_INTERFACES`、`_MARKET_FLOW_INTERFACES`、`_DATE_REDUNDANT_INTERFACES`、`_PARAM_DEFAULTS`）。见 [steps-detail.md](references/steps-detail.md)。
   - ⚠️ 若显式 DDL 里**没有** `date` 列但响应带 `date`，必须把接口加入 `_DATE_REDUNDANT_INTERFACES`，否则 `insert_df` 会报 `No such column date`（它按 `df.columns` 拼 INSERT）。`time` 列若要保留就留在 DDL 里。
5. **订阅型另走** `panda_subscriber.py` 的 `_CHANNELS`（DDL + INSERT 配置，五档用 `Array(Float64)`，全字段落库）。**DDL 末尾同样必须带 `insert_time DateTime64(3) DEFAULT now()`**（落点 2），并靠 `_ensure_tables()` 对已存在表补列兜底。见 [steps-detail.md](references/steps-detail.md)。
6. **自动抓取**：在 `scripts/pstock_auto_fetch.py` 的 `MARKET_FAST`/`MARKET_BIG`/`FOCUS` 归类；股票池从 `row["ts_code"]` 读，传给上游前 `.split(".")[0]` 还原裸码。
7. **接入菜单/元数据**：
   - **新增单/少量接口**：用 [scripts/add_ps_new_interfaces.py](scripts/add_ps_new_interfaces.py)（改顶部 `NEW_INTERFACES` 与 `ANCHOR_AFTER`）——只增量插入新节点、锚定到指定现有接口之后，**不动历史接口顺序**。跑 `--dry-run` → 实跑。
   - **首次全量接入**：`scripts/migrate_pstock_to_custom.py`（全量重建 anchor 链）+ `scripts/reorder_pstock_menu.py`（按 html 顺序重排）。⚠️ `reorder_pstock_menu.py` 硬编码 `WHERE id BETWEEN 30 AND 53`，**新接口 id≥54 会被漏掉**，新增单接口不要跑它。
   - 改 `interface_name` 用 `scripts/rename_ps_configs.py`（读旧行+插新+删旧）。
8. **文档链接**：把 `ps_接口 → 文档函数` 映射加进 `scripts/fill_ps_doc_urls.py` 的 `OVERRIDES`（**每对接地的 get/subscribe 撞名接口各加一条**，否则订阅版会被自动映射成 get 函数或报 unresolved），跑 `--dry-run` → 实跑，写 `doc_url = file:///.../pandastock_local.html#/api/<function>`。前端 `resolveDocUrl()`（`src/utils/doc-url.ts`）已把 `file://` 转成同源 `/pandastock_local.html#...`，无需再改。
9. **前端手写菜单（易漏！）**：后端菜单/元数据接好后，接口仍不会出现在前端——必须手动改 `frontend/src/router/modules/pstock.ts`（`gen_routes.py` 只生成 `tushare.ts`，不碰这个文件）。按文档 `__apis_data__` 的 **group name**（如「板块数据」）检查 PandaStock 的 `children` 下是否已有对应三级分组：**有就复用，没有才新建**（分组项 `component: Layout`、`meta.pathId: other-data-pandastock-<短名>`，`redirect` 到首个接口）。再按文档接口顺序加菜单项：`component: () => import("@/views/product/pandastock/interface.vue")`，`meta: { title: 文档中文名, pathId: od-ps-pstock-<短名>-<接口短名>, interface: "<ps_接口>" }`。`interface.vue` 已内置查询（读表）+ 拉取（get/dated，`v-if="!isSubscriber"` 自动隐藏订阅版的拉取按钮）+ 参数表单（从 `/api/pstock/interfaces` 取），**无需为每个接口另写页面**。详见 [steps-detail.md](references/steps-detail.md)。
10. **同步输出参数**：跑 `scripts/sync_ps_outputs.py --dry-run` → 实跑，以 CH 真实列为准重建 `api_infos.json` 的 `outputs`（保留旧中文描述；`insert_time` 描述「入库时间」；`code` 的旧描述自动迁移给 `ts_code`）。改完必须让缓存失效（见步骤 11 的 generate-configs 或重启 9001），否则「接口信息 → 输出参数」仍显示旧字段。
11. **重新生成**：`POST /api/meta/fill-missing`、`POST /api/sync/generate-configs`（同时 `reload_outputs_cache()`，使步骤 10 的 outputs 立即生效）、`POST /api/sync/generate-routes`（重排菜单后必须生成路由）。
    - ⚠️ **别顺手调 `POST /api/meta/batch-update-order-by`**：它是 `api_infos.unique_keys → sys_interface_meta.order_by` 的反向覆盖。若 api_infos 里还是旧值（历史残留 `code`），跑它会把**错误**主键写回元数据，把已修好的对齐全部倒退。只有「元数据丢了、api_infos 才是对的」时才用它；正常方向是「表 ORDER BY → meta.order_by → api_infos.unique_keys」。
    - 接口主键对齐统一走：`ALTER sys_interface_meta.order_by` → 刷 meta 缓存 → `POST /api/meta/sync-unique-keys-to-api-infos`（见上文「主键与排序键漂移」）。
12. **校验**：跑 [scripts/verify_ps_onboarding.py](scripts/verify_ps_onboarding.py) 做端到端一致性检查（**已含 outputs↔表列 diff + 实时表 insert_time 检查 + 接口主键↔表 ORDER BY 检查**——实时表缺 `insert_time`、meta/unique_keys 与排序键不一致、排序键只有 `ts_code` 却含明细列，都会直接 FAIL），再按 [pitfalls.md](references/pitfalls.md) 冒烟 fetch/query；前端改完跑 `vue-tsc --noEmit --skipLibCheck`（本项目有 53 条既有错误基线，只要本次改动文件 0 新增即可，**不 build**）。另需浏览器实测新菜单：其他数据 > PandaStock > 新分组 > 接口，进页面自动读表、点「立即拉取」落库，并确认表格最后一列有「入库时间」且新拉的行 insert_time ≈ 当前时刻。

## 批量/首次接入（历史流程，供参考）

已落地脚本均在 `backend/scripts/`（CH HTTP 直连 192.168.1.88:8123）：`migrate_pstock_to_custom.py`（建菜单+config+api_infos）→ `reorder_pstock_menu.py`（按 html 顺序重排 anchor）→ `rename_ps_configs.py`（改名）→ `rebuild_ps_tables.py` + `exec_ps_rebuild.py`（表结构迁移）→ `fill_ps_doc_urls.py`（文档链接）。设计留档 `.ps_rebuild_design.md`、映射 `.ps_key_mapping.json`。新增单接口通常只需其中相关几步，不必全跑。

## 参考索引

- [naming-mapping.md](references/naming-mapping.md) — 命名规则、接口完整映射表、撞名处理
- [schema-rules.md](references/schema-rules.md) — ts_code 转换（Python+SQL）、时间列/排序键规范、特殊表结构、迁移模板
- [steps-detail.md](references/steps-detail.md) — 每一步的代码位置、模板与订阅型专项
- [pitfalls.md](references/pitfalls.md) — 所有踩过的坑、环境约束、校验命令、授权边界

## 可复用脚本

- `scripts/add_ps_new_interfaces.py` — **新增单/少量接口首选**：增量建菜单节点 + config + api_infos，锚定现有接口之后，不动历史顺序（改顶部 `NEW_INTERFACES`/`ANCHOR_AFTER`）。
- `scripts/verify_ps_onboarding.py` — 端到端一致性校验（`--interface ps_xxx` 单接口 / 全量扫描）。
- `scripts/add_ps_insert_time.py` — **补历史**：给已存在且已有数据的实时表补 `insert_time` 并按数据时间回填（`--dry-run` / `--only ts_ps_xxx`；非实时表与已有该列的表自动跳过）。新接口建表自带该列，通常**不需要**跑它。
- `scripts/sync_ps_outputs.py` — 以 CH 真实表结构为准重建 `api_infos.json` 的 `outputs`（保留旧中文描述、`code` 描述迁给 `ts_code`、`insert_time` 标「入库时间」；`--dry-run` / `--only ps_xxx`；自动备份 json）。**新增接口必跑**，否则输出参数里没有「入库时间」。
