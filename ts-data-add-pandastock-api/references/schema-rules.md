# 表结构规范

## ts_code 转换

**Python 侧**（抓取落库）：`pstock_service.to_ts_code()`，规则：

```python
s = str(code).strip()
if not s or "." in s: return s          # 已有后缀原样
if not s.isdigit() or len(s) != 6: return s  # 非 6 位（buy/sell、市场空值）原样
if s[0] in ("0","3"): return s + ".SZ"
if s[0] == "6" or (s[0]=="9" and not s.startswith("920")): return s + ".SH"
if s[0] in ("8","4") or s.startswith("920"): return s + ".BJ"
return s + ".SZ"
```

⚠️ 920 是北交所新号段，必须在 `9→SH` 之前判断。

**SQL 侧**（历史数据迁移）：

```sql
multiIf(
  position(code,'.')>0, code,
  startsWith(code,'6') OR (startsWith(code,'9') AND NOT startsWith(code,'920')), concat(code,'.SH'),
  startsWith(code,'8') OR startsWith(code,'4') OR startsWith(code,'920'), concat(code,'.BJ'),
  concat(code,'.SZ')
) AS ts_code
```

⚠️ 判列是否数值只能用 `is_numeric_dtype`：项目开了 pandas `future.infer_string`，字符串列 dtype 是 `str` 不是 `object`；用 `dtype != object` 判会把股票代码当数值 → 建表 Float64 → `Code 53 Type mismatch`。

## 时间列规范

- `trade_date Date` + `trade_time DateTime`：统一派生，便于排序过滤。
- 响应无时间字段的快照接口（EA-DDE / big_order / chip_data / dark_rank / thousand_level）：补抓取当天 `trade_date`，否则 CH 填 `1970-01-01`。
- 市场资金流 5 张：删冗余字符串列 `time`/`date`，只留 `trade_date` + `trade_time`。
- **快照类无时间字段**：加 `insert_time DateTime64(3) DEFAULT now()` 进排序键，每次抓取留一份历史快照。当前集合 `_SNAPSHOT_WITH_INSERT_TIME = {ps_l2_data_cur_real, ps_ddx_data_cur_real, ps_stock_ea_dde, ps_stock_dark_rank}`。
- **入库时间 `insert_time` 全覆盖规范（2026-11-18）**：所有**实时** PandaStock 表都要有 `insert_time DateTime64(3) DEFAULT now()` 审计列，用于知道每行实际入库时刻。分两种用途，别混：
  1. **进排序键**（防快照多轮覆盖）：仅无其它精确时间列的快照大包——`ts_ps_l2_data_cur_real`/`ddx_data_cur_real`(DateTime 无默认值，service 注入)/`stock_ea_dde`/`stock_dark_rank`/`stock_thousand_level_order`。
  2. **普通列不入排序键**（纯审计）：其余实时表已有 `trade_time` 在排序键可区分轮次，insert_time 只记录入库时刻。新数据走 `DEFAULT now()`（insert_df/订阅 INSERT 都不显式写该列→自动生效，**无需改 service 代码**）。
  - **非实时表不加**：`ts_ps_stock`(股票列表)、`ts_ps_stock_ddx_history`、`ts_ps_stock_transaction_history`。判定口径（2026-11-18 老板定）：**标题含「实时」→ 一律加（代码 `_should_ensure_insert_time()` 强制覆盖排除名单）；不含「实时」→ 像实时就先问老板，明确非实时才登记名单**。注意 `mode` 不能当依据——股票列表/历史大单都标 `snapshot`。
  - 补历史表用 `backend/scripts/add_ps_insert_time.py`（`--dry-run`/`--only`），ADD COLUMN + `ALTER TABLE UPDATE insert_time=<数据时间表达式> WHERE 1 SETTINGS mutations_sync=2`；数据时间取各表 `trade_time`/`trade_date`+String 时分秒/`date_time`，1970 零值兜底 `now()`。回填后老行 insert_time=数据时间、新行=now()，验证 `insert_time > 数据时间` 的行即新数据。
  - 🔥 **建表 DDL 必须自带该列**，不能只对已存在表 ALTER：`panda_client.PSTOCK_REGISTRY` 的显式 `ddl`、`panda_subscriber._CHANNELS` 的 ddl 末尾都写 `insert_time DateTime64(3) DEFAULT now()`；`pstock_service.ensure_table` 两条建表路径后调 `_ensure_insert_time_column()`（`ADD COLUMN IF NOT EXISTS` 兜底，`_NO_INSERT_TIME_TABLES` 排除非实时表），`PandaSubscriber._ensure_tables` 对已存在表同样兜底。否则表重建（迁移/换表名/动态建表）后该列消失。
  - **同步 `api_infos.json` 的 outputs**：加列后必须跑 `backend/scripts/sync_ps_outputs.py`，否则「接口信息 → 输出参数」看不到 insert_time。见 steps-detail「同步输出参数」。
  - **新增接口最小动作（照做即可，别凭记忆）**：
    1. 判定要不要加：标题含「实时」→ 直接加；不含 → 收集证据（mode / 是否有 `trade_time`/`time` / 是否按日回补），**像实时就必须问老板**，明确非实时才不加；
    2. 要加 → 显式 DDL（`PSTOCK_REGISTRY[...]["ddl"]` 或 `_CHANNELS[...]["ddl"]`）列定义末尾加 `insert_time DateTime64(3) DEFAULT now()`；
    3. 不加 → 表名登记 `pstock_service._NO_INSERT_TIME_TABLES`（不登记会被兜底加列）；
    4. 跑 `scripts/sync_ps_outputs.py --only ps_xxx` 让 outputs 有该列（desc「入库时间」）；
    5. 跑 `scripts/verify_ps_onboarding.py --interface ps_xxx`，必须 0 问题（缺列、白名单与「实时」标题矛盾都会 FAIL）。
- **分时类**（time_line / auction_time_line）：排序键直接用 `time String`（HH:MM:SS），**不派生 trade_time**，否则 `No such column trade_time`。集合 `_TIME_AS_SORTKEY_INTERFACES`。
- 日级列（`字段名[YYYYMMDD]`）用 `_coerce_value` 保留文本指标，不能只取数值。分钟读数才走 `_to_float`。
- `dt_fallback_time` 是批次级兜底：个别行缺指标只能 skip，不能借 fallback 造 `dt=今天09:25` 空行。

## ORDER BY / PARTITION 范式

ReplacingMergeTree 去重键 = **完整 ORDER BY**（`_ver` 只决定留哪份）。要点：

- 有 `ts_code` 的表：`ts_code` 必须排在 ORDER BY 第一位，防跨股票互相覆盖。
- 时间列随后：`trade_date` / `trade_time` / `time` / `insert_time`。
- 快照大包：`ORDER BY (ts_code, insert_time)`。
- 历史/逐笔：`ORDER BY (ts_code, trade_date, time, ...)`，加 `PARTITION BY toYYYYMM(trade_date)`。
- 市场资金流（无 code）：`ORDER BY (trade_date, trade_time)`。
- 想保留每次插入 → ORDER BY 加每行唯一列（`_uid UInt64 DEFAULT generateSnowflakeID()`，INSERT 不带该列走默认值）。
- 🔥 **排序键必须覆盖所有「一行一值」的明细维度**，只写 `ts_code` 只对「一代码一行」的列表/快照表成立（如 `ts_ps_stock` 股票列表）。带分钟、时点、价位的表必须补上对应维度：
  - 分钟K线 `ts_ps_stock_minute_real` → `ORDER BY (ts_code, date_time)`
  - 分价明细 `ts_ps_stock_price_summarize` → `ORDER BY (ts_code, price)`
  - 自检：`SELECT count(), uniqExact(ts_code) FROM ts_ps_xxx` 两个数接近 1，而表里又有 `date_time`/`price`/`time` 等明细列 → 排序键太窄，数据正在被去重。
- 🔥 **动态建表的时间列候选只有 `trade_time/trade_date/time/date_time/insert_time`**（`pstock_service.ensure_table`）。时间列名不在其中、或压根无时间列的表（分价明细、筹码峰这类），**必须写显式 `ddl`**，否则每次重建都退化成 `ORDER BY (ts_code)`。
- **接口主键必须等于这条 ORDER BY**：`sys_interface_meta.order_by` 与 `api_infos.json` 的 `unique_keys` 逐列一致（顺序也算），见 SKILL「主键与排序键漂移」。

## 特殊表结构

- **千档** `ts_ps_stock_thousand_level_order`：请求参数注入真实 `ts_code`；原 code(buy/sell) → `side`；levels 拆 CK Nested 平行数组（`lv_level Array(Int32), lv_type Array(String), lv_price Array(Float64), lv_volume Array(Int64), lv_orders Array(Int64), lv_details Array(Array(Float64))`）；`ORDER BY (ts_code, trade_date, side, insert_time)`。写入走 `_insert_thousand_level()` 显式 INSERT，不走通用 insert_df。
- **订阅快照** `ts_ps_stock_real_sub`：全字段落库 23 列，五档 `Array(Float64)`（buy_five/buy_five_vol/sell_five/sell_five_vol），`ORDER BY (ts_code, trade_time)`。
- **订阅逐笔** `ts_ps_l2_transaction_all`：`ORDER BY (ts_code, trade_time, seq)`；**订阅十档** `ts_ps_l2_stock_money_flow_all`：`ORDER BY (ts_code, trade_time)`，bids/asks 数组。
- **筹码峰** `ts_ps_stock_chip_data`：补 `close_profit`/`avg_cost`（来自响应顶层，`_chip_top_fields()`），`ORDER BY (trade_date, ts_code, prices)`。
- **历史大单** `ts_ps_stock_ddx_history`：旧数据 code 列存的是日期（bug），迁移时 `toDate(code) AS trade_date`，真实 ts_code 从请求参数注入；旧数据无股票代码 → 丢弃。

## 改老表迁移流程（_new 表法）

CK **排序键列无法原地 `RENAME COLUMN`（Code 524）**，只能换表名：

1. `CREATE TABLE ts_ps_xxx_new ... ENGINE = ReplacingMergeTree ORDER BY (...) AS SELECT <转换> FROM ts_ps_xxx;`
2. 校验行数/格式：`SELECT count(), countIf(...) FROM ..._new`。
3. `DROP TABLE ts_ps_xxx;` → `RENAME TABLE ts_ps_xxx_new TO ts_ps_xxx;`
4. 回填脚本：`backend/scripts/rebuild_ps_tables.py`（生成 SQL）+ `exec_ps_rebuild.py`（create/drop_old/rename 三模式）。

⚠️ `OPTIMIZE ... DEDUPLICATE BY` 必须覆盖全部排序键（否则 Code 8）；去重前用 `get_table_sorting_key()` 补列。普通 MergeTree 不支持 FINAL（181）。
