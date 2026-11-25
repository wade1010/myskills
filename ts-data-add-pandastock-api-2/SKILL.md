---
name: ts-data-add-pandastock-api
description: 给 ts_data 添加新 PandaStock 接口、或改造已有 PS 接口表结构时使用。覆盖：接口注册 6 处配置（panda_client PS_INTERFACES / api_infos.json / rebuild_ps_tables / sys_interface_meta / pstock_service / 前端 pstock.ts 菜单路由）、表结构设计决策（1行/调用 vs 每笔一行 vs 全市场大包展开）、time/date 冗余清理规范（trade_time 才是规范列）、排序键设计与唯一性验证、ClickHouse 重建迁移套路（排序键列不能 ALTER UPDATE）、0 点跨天 trade_date 误写修复、raw_*.json 原始响应定位。当用户说「加个 pandastock 接口」「这个表结构不好」「value 太大了要不要展开」「time 字段不要存」「改成一次调用存一行」「order by 和主键改一下」时触发。
agent_created: true
---

# ts_data PandaStock 接口接入与表结构改造

## 0. 全景：改一个 PS 接口要动的地方（缺一不可）

| # | 文件 | 作用 |
|---|---|---|
| 1 | `backend/app/services/panda_client.py` 的 `PS_INTERFACES` | 接口注册 + **显式 DDL**（快照类必须写，否则动态建表退化） |
| 2 | `backend/assets/api_infos.json` | outputs（前端动态取列）/ unique_keys / date_column |
| 3 | `backend/scripts/rebuild_ps_tables.py` 的 `_TABLES` | 建表脚本同步；简单表**不写条目**走通用动态建表，加注释说明 |
| 4 | `sys_interface_meta`（ClickHouse） | `order_by` / `primary_keys`，用 `ALTER TABLE ... UPDATE` 改（mutation 要等 is_done） |
| 5 | `backend/app/services/pstock_service.py` | 仅当显式 INSERT（平行数组类）才改 |
| 6 | `frontend/src/router/modules/pstock.ts` | **「其他数据 → PandaStock」侧边菜单**。按文档分组挂到「个股数据/Level2和大单/订阅数据/板块数据」对应 children 下，path `/other-data/pandastock/<分组>/<接口名>`，meta.title=文档 name、meta.interface=ps_xxx，组件统一 `@/views/product/pandastock/interface.vue` 动态渲染（query/fetch 表单与表格全自动，无需写新组件）。注意：**路由模块改动 vite 不热更新，浏览器要 Ctrl+F5** |
| 7 | `sys_interface_menus`（ClickHouse） | **「数据接口」菜单的树数据源**（与第 6 处是两套独立菜单体系，都要加）。INSERT 一行：id=自增、parent_id=PandaStock 分组目录 id（58=Level2和大单/59=个股数据/60=板块数据/61=A数据源）、name=接口名、level=4、interface_type=1、menu_path=`数据接口/PandaStock/<分组>`、anchor_path=`数据接口/PandaStock/<分组>/<上一个接口显示名>`、anchor_position=after。**config 必须是完整标准结构**（只有 title/desc 的话 menu-management 会显示「参数 0 / 输出 0」）：`{"title":..., "desc":api_infos.description, "inputs":api_infos.inputs, "outputs":api_infos.outputs, "source":"pandastock", "mode":registry.mode, "subject":registry.subject, "unique_keys":api_infos.unique_keys[, "date_column":api_infos.date_column]}` |
| 8 | `frontend/src/router/modules/tushare.ts` | **「数据接口」一级侧边栏 = 本文件的静态路由**（gen_routes.py 生成的快照，改库不会自动更新）。两种方式：① 调 `POST /api/sync/generate-routes` 重新生成（会包含新行，但锚点拓扑排序可能把后插的接口排到组尾，生成后要人工核对组内顺序）；② 手动在对应分组 children 里按文档顺序插入路由块：path=`/2/c29/c<分组id>/<接口名>`、name=`2C29C<分组id大写><驼峰接口名>`、pathId=`c<行id>`、meta.interface=接口名、组件统一 `@/views/tushare/interface/index.vue`。注意 tushare.ts 是生成文件，手改后下次 regen 会被重排 |

**注意**：PandaStock 接口有两套菜单，缺一不可——①「其他数据 → PandaStock」走静态路由 pstock.ts（第 6 处）；②「数据接口 → PandaStock」+ 通用数据页走 sys_interface_menus（第 7 处）+ tushare.ts（第 8 处）。`/#/config/menu-management` 页面管理的是第 7 处那套树。**缓存坑**：menu-management 页面走 `/api/custom-menus/unified-tree`（实时读库无缓存），但数据接口侧边栏是 tushare.ts 静态路由（第 8 处）+ 数据页内菜单树 `/api/menu`（doc_parser 进程级 `_menu_cache`，永不自动过期）——绕过 API 直接 INSERT sys_interface_menus 后必须重启后端；2026-11-19 起已给 custom-menus/custom-interfaces 的全部写端点加 `invalidate_menu_cache()`，走 API 改菜单无需重启。**编码坑**：往 ClickHouse 发含中文的 SQL 必须 UTF-8 文件 + `curl --data-binary @file`，PowerShell 内联中文会按 GBK 发送存成乱码。**别在脚本里 import panda_client**：会拖起 app.services.__init__ → database 全链路初始化，独立脚本要硬编码 registry 数据。

- 代码注册走 `panda_client.get_interface_registry()`；`api_infos.json` 由 `api_info_cache.py` **启动时加载**→ 改完必须重启后端。
- **title 以文档名为准，六处同步（2026-11-19 全量对齐）**：接口显示名唯一权威来源是 pandastock_local.html 的接口名（如「主力评分数据」，不要自创「获取个股主力评分数据」这种变体）。需同步的六处：api_infos.json title、PSTOCK_REGISTRY title、sys_interface_menus config.title、pstock.ts 路由 meta.title、tushare.ts（跑 generate-routes 自动跟随 api_infos）、前端页面展示。审计法：解析 docs/pandastock_local.html 的 `__apis_data__` JSON（doc id 去 get_ch_/subscribe_ch_ 前缀补 ps_），逐接口比对五处 title，有不一致即修。注意改 api_infos/registry 后必须重启后端（api_info_cache 启动时加载），再跑 generate-routes。
- **outputs 顺序规范（2026-11-19 全量已应用）**：`api_infos.json` 每条目的 outputs 数组，排序键（unique_keys/order_by）列**按键顺序排在最前面**，其余列保持原相对顺序（insert_time 这类技术列保持在尾部）。输出参数只存 api_infos.json（sys_interface_meta 无 outputs 列）；改过排序键的接口要顺手检查 outputs 顺序是否同步，否则前端列展示与主键语义不一致。
- **outputs 以落库表结构为准，不是上游原始返回（2026-11-19 审计确立）**：接口字段改造（time→trade_time 拼接日期、code→ts_code、整包返回展开成多笔、派生 trade_date）后，api_infos.json 和 sys_interface_menus 的 config.outputs 必须同步改，否则 menu-management 的「参数/输出」数量、通用数据页的列都是错的。审计法：`system.columns WHERE table LIKE 'ts\\_ps\\_%'` 逐表比对 config.outputs（insert_time 尾部属规范内差异）。上游恒空无表的接口（如 ps_stock_transaction_real/ps_stock_dark_rank_history）按同构接口预期结构手工填并在 desc 注明。
- 订阅类（`*_sub`）不在上面体系里，落库在 `backend/app/services/panda_subscriber.py` 的 `_CHANNELS`（ddl + insert SQL）+ `_rows_*` 解析函数。
- 上游原始响应落盘：`backend/scripts/pstock_raw_snapshots/raw_YYYYMMDD_HHMMSS.json`（每 300s 攒批，一个文件混 18 个接口，搜 `"interface": "<name>"` 定位；条数规律：FOCUS 组=8 的倍数，MARKET 组=2）。

## 1. 表结构设计决策树（先定「一行是什么」）

```
上游响应形状？
├─ 裸 list / list[{...}]，每条是一笔独立记录（逐笔成交）
│    → 每笔一行，ReplacingMergeTree 按 id 去重，id 需 uniqExact 验证
├─ dict{buy:{levels:[...]}, sell:{...}}（千档）或 {c90,c70,prices,volumes}（筹码峰）
│    → 一次调用=1行，明细拆平行数组（lv_price Array...），显式 INSERT
│      千档 buy/sell 各一行 or 拆 buy_/sell_ 前缀列合成 1 行（后者与上游 1:1，推荐）
│      冗余字段直接删：lv_type(买N/卖N) 由 side+level 可推导
├─ dict{date, value:"[[...],...]"}（全市场大包，value 是 JSON 字符串装 5000+ 条）
│    → 必须展开成每股一行！整包一行会 343KB/行且不可查（dark_rank 教训：57MB→5MB）
└─ dict 单条记录 → 通用 insert_df 一行
```

**排序键原则**：`(ts_code, trade_date, [id 或 insert_time])` 三件套就够，不要把业务列（price/volume/direction）塞进键。id 唯一性先验证：

```sql
SELECT count(), uniqExact(ts_code, trade_date, id) FROM ts_data.<table>;  -- 两值相等才能当键
```

## 2. 时间字段规范（time 冗余清理）

`trade_time`（DateTime）是唯一规范时间列，原始字段一律不落库：

| 上游字段形态 | 处理 | 机制 |
|---|---|---|
| `time:"HH:MM:SS"` + `date` | 拼 `trade_date`+`time` → trade_time，删 time、删 date | `_derive_date_columns` + `_TIME_REDUNDANT_INTERFACES` + `_DATE_REDUNDANT_INTERFACES` |
| `time:"2026-11-17 10:53:07"`（完整时间戳，订阅类） | `_parse_dt(time, recv_dt)` → trade_time，不存 time | panda_subscriber 里直接删字段 |
| **无任何时间字段**（千档/筹码峰/big_order 等） | trade_date 补抓取当天 | `_TODAY_TRADE_DATE_INTERFACES`（注意 `_apply_interface_fixes` 在 `_derive_date_columns` **之前**跑，fix 里不能引用 trade_date，保留 date 列交给后续派生） |

加入集合时注释必须写清：为什么冗余 + 物理表已 DROP COLUMN time，转完不删 df 列 `insert_df` 会报 `No such column`。

## 3. 显式 INSERT 模板（平行数组类）

`_insert_thousand_level` / `_insert_chip_data` 在 `pstock_service.py`：
- `fetch_and_store` 里加派发分支（在通用 insert_df 之前，带 `include_raw` 回填）；
- 按 `ts_code` groupby，一行 append 一次；DateTime 列失败兜底 `datetime.now()`；
- `ensure_table` 已按 DDL 建好表，不用再造。

## 4. ClickHouse 迁移套路（192.168.1.88:9000 ts_data）

```python
# 标准流程：旧表 rename 留 bak → 新结构建表 → 回灌 → 验证 → （几天后）DROP bak
CREATE TABLE T_new (...新DDL...);
INSERT INTO T_new SELECT ... FROM T;          -- 列重组/展开在 SELECT 里做
RENAME TABLE T TO T_bak_YYYYMMDD;
RENAME TABLE T_new TO T;
```

- **排序键列不能 `ALTER TABLE ... UPDATE`**（报错），必须重建表回灌；非排序键列可直接 `ALTER DROP COLUMN`。
- **`MODIFY ORDER BY` 只能改排序键的非主键部分**：主键必须是新 sorting key 的前缀，想把主键列顺序换位（如 `(ts_code, trade_time)` → `(ts_code, trade_date, trade_time)`）会报 `Primary key must be a prefix of the sorting key` → 只能重建表。
- 展开大 JSON 时在 Python 侧迁移（读出 value → json.loads → 批量 INSERT），code 转 ts_code 用 `6位+9/6开头→SH, 8/4/920→BJ, 其余→SZ` 逻辑。
- 键冲突靠 ReplacingMergeTree 合并：留 insert_time 大（新）的，收尾 `OPTIMIZE TABLE T FINAL`。
- meta 改完等 mutation：`SELECT is_done FROM system.mutations WHERE table='sys_interface_meta' AND is_done=0`。

## 5. 验证清单（每次改完必做）

```bash
python -m py_compile <改动的py>; python -c "import json;json.load(open('api_infos.json',encoding='utf-8'))"
```
- `DESCRIBE TABLE` 列序、`system.tables.sorting_key`、行数、按天 `GROUP BY trade_date`、抽样 TOP5 看数据合理性；
- **0 点跨天坑**：`_TODAY_TRADE_DATE_INTERFACES` 的接口在 0 点后测试会把 trade_date 写成新的一天 → `UPDATE trade_date='昨天'`（排序键列→重建表修复），与已有行键冲突时 Replacing 留新的（insert_time 更晚=更新的数据，正确）；
- 提醒用户重启后端（api_info_cache + 订阅线程都在后端进程里）。

## 6. 实测拉取踩坑速查（2026-11-19 主力评分接入实战）

- **最大坑——fetch/query 请求体必须嵌套 params**：`POST /api/pstock/<iface>/fetch` 的 body 是 `{"params": {"code": "000001"}}`（PstockFetchRequest 嵌套结构）。发成平铺 `{"code": "000001"}` 不会报错——pydantic 静默把 params 解析成 None → 上游收到空参数 → 返回 `{}` → rows=0。前端代码一直是对的，只有手写 curl 会踩。判别方法：resp 空时先看后端 WARNING 日志（`fetch_and_store` 已永久保留「resp类型/keys/预览」诊断输出），NATS 空响应 `{}` ≠ 服务故障，九成是参数没送到。
- **独立探测脚本**：跑 panda_client 相关脚本必须 `cwd=backend`（否则读不到 .env → NATS Authorization Violation）；`pc.request(subject, params)` 返回**单值**不是 tuple；脚本里别 import panda_client（拖起全链路初始化，见编码坑一节）。
- **启动/停止后端实例**：起进程用工具的 run_in_background 托管（`Start-Process` 起的会被沙箱回收）；杀进程用 `Get-NetTCPConnection -LocalPort <port>` 拿 PID + `Stop-Process -Id <pid> -Force`（TaskStop 不认 shell command_id）。多实例分工只靠 `APSCHEDULER_DISABLED=true` 环境变量（API 副本不跑定时任务）；曾加过 `PANDA_SUBSCRIBER_DISABLED` 实例级订阅禁用代码，2026-11-19 已删——禁订阅统一走页面开关（system_config `panda.subscriber.enabled`）。
- **改完 title/outputs 的生效链**：api_infos.json + PSTOCK_REGISTRY 改动 → 必须重启后端（api_info_cache 启动时加载）→ 再 `POST /api/sync/generate-routes` 重建 tushare.ts → 浏览器 Ctrl+F5。任何一环漏了都会出现「库里改了页面没变」。

## 7. 已改造接口速查（2026-11-18/19）

| 表 | 一行粒度 | 键 | 备注 |
|---|---|---|---|
| ts_ps_stock_thousand_level_order | 1次调用=1行（buy_/sell_ 前缀列） | ts_code, trade_date, insert_time | MergeTree 全留快照 + TTL 90d |
| ts_ps_stock_chip_data | 1次调用=1行（prices/volumes 数组 + c90/c70 拆标量） | 同上 | |
| ts_ps_stock_l2_laster_transactions_sa | 每笔一行（曾 1 行化后还原） | ts_code, trade_date, id | time 不落库 |
| ts_ps_stock_price_summarize | 每行一价位 | ts_code, trade_date, price | trade_date 补抓取当天 |
| ts_ps_stock_dark_rank | 每股一行（value 大 JSON 展开） | trade_date, ts_code, insert_time | 57MB→5MB |
| ts_ps_stock_l2_fund_flow_sa / ts_ps_stock_real_sub | — | — | time 列已删（trade_time 规范化） |
