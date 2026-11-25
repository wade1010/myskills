# 分步实现细节

## 步骤 2：注册 registry

文件：`backend/app/services/panda_client.py` 的 `PSTOCK_REGISTRY: Dict[str, Dict[str, Any]]`。

```python
"ps_新接口": {
    "title": "中文显示名",
    "subject": "文档里的 topic（原样）",
    "mode": "snapshot",   # snapshot | dated | subscriber
    "params": [
        {"name": "code", "type": "str", "required": "Y", "desc": "股票代码，如 000001"},
    ],
    # 需自定义排序键/时间列时，写显式 DDL（表名写物理名 ts_ps_xxx）：
    # 实时接口 DDL 末尾必须带 insert_time（非实时接口不加，并登记 _NO_INSERT_TIME_TABLES）
    "ddl": ("CREATE TABLE IF NOT EXISTS ts_ps_xxx ("
            "ts_code String, trade_date Date, ... , "
            "insert_time DateTime64(3) DEFAULT now() "
            "ENGINE = ReplacingMergeTree ORDER BY (trade_date, ts_code) "
            "PARTITION BY toYYYYMM(trade_date)"),
},
```

- `mode=dated` 且可按月回补时加 `"backfill": "monthly"`。
- 上游损坏/恒空接口加 `"enabled": False`，接入脚本会跳过。
- 前端动态表单从 `params` 渲染；`desc` 从文档 `returns.shape` 匹配。
- 不配 `ddl` 时走 `dynamic_table_service` 按 df 推断列类型建表，排序键 `ts_code` + 时间列；该路径**不会**产生 insert_time，靠 `ensure_table` 里 `_ensure_insert_time_column()` 兜底补列（非实时表必须先进 `_NO_INSERT_TIME_TABLES`，否则也会被补上）。
- **实时接口判定（别只看 mode）**：标题含「实时」→ 直接带 `insert_time`；不含「实时」但像实时（有 `trade_time`/`time`、每次拉当前时点）→ **先问老板**；明确历史/列表/维度（按日回补、全量覆盖）→ 不加，登记 `_NO_INSERT_TIME_TABLES`。`mode=snapshot` 不代表实时——`ps_stock`（股票列表）、`ps_stock_ddx_history`（历史大单）都标 `snapshot`。
- 代码兜底：`pstock_service._should_ensure_insert_time(table)` 对「标题含实时」强制加列（无视排除名单），其余按名单；漏登记只会多一列，不会少列。

## 步骤 3-4：服务层钩子

文件：`backend/app/services/pstock_service.py`。链路：`fetch_and_store()` → `panda_client.request(subject, params)` → `response_to_dataframe()` → 请求参数注入 code → `_apply_interface_fixes()` → chip 顶层字段 → `_derive_date_columns()` → 快照 insert_time → `ensure_table()` → `insert_df`。

需要在集合/分支里登记的接口：

| 钩子 | 作用 | 当前成员 |
|---|---|---|
| `_SNAPSHOT_WITH_INSERT_TIME` | 注入毫秒 insert_time，防同秒多轮去重（**该表 insert_time 须在排序键里**） | l2_data_cur_real, ddx_data_cur_real, ea_dde, dark_rank |
| `_NO_INSERT_TIME_TABLES` | **非实时表白名单**：不加 insert_time，`_ensure_insert_time_column` 跳过 | ts_ps_stock, ts_ps_stock_ddx_history, ts_ps_stock_transaction_history |
| `_TODAY_TRADE_DATE_INTERFACES` | 响应无时间字段，trade_date 取当天 | ea_dde, big_order, chip_data, dark_rank, thousand_level_order |
| `_TIME_AS_SORTKEY_INTERFACES` | 分时表用 time 字符串做排序键，不派生 trade_time | stock_time_line, stock_auction_time_line |
| `_MARKET_FLOW_INTERFACES` | 删冗余 time/date 字符串列 | 5 张市场资金流 |
| `_PARAM_DEFAULTS` | 上游参数缺省会返回空，必须显式传 | ps_stock_minute_real: {minute:1} |

`_apply_interface_fixes()` 里的特殊分支（按需扩展）：

- `ps_stock_thousand_level_order`：code(buy/sell)→side，真实 code 从 params 注入 ts_code，return 后交给 `_insert_thousand_level()`。
- `ps_stock_ddx_history`：code 列存日期→trade_date，真实 code 从 params 注入。
- 分笔类：`time` 若为 `HH:MM:SS`（8 位）补 `trade_date + " "` 前缀，否则被误判为 `%Y%m%d`。
- `ps_stock_real`：删上游拼错列 `sell_file_vol`（保留正确的 sell_five_vol）。
- 通用：code 列 apply(to_ts_code) 后 drop。

## 步骤 5：订阅型接口

文件：`backend/app/services/panda_subscriber.py`，`_CHANNELS` 字典按物理表名配置，每张含 `ddl` + `insert`：

```python
_CHANNELS = {
"ts_ps_xxx": {
    # DDL 末尾必须带 insert_time（类实时表都算实时，无一例外）
    "ddl": """CREATE TABLE IF NOT EXISTS ts_ps_xxx (
        ts_code String, trade_time DateTime, ..., 
        insert_time DateTime64(3) DEFAULT now()
    ) ENGINE = ReplacingMergeTree ORDER BY (ts_code, trade_time)
      PARTITION BY toYYYYMM(trade_time)""",
    "insert": """INSERT INTO ts_ps_xxx (ts_code, trade_time, ...) VALUES""",
    "subject": "订阅 topic（原样）",
},
}
```

- 收数据时先 `to_ts_code()` 再写；五档用 `Array(Float64)`；全字段落库，不要只存 `data` JSON 字符串。
- 订阅通道与 get 接口撞名时接口名加 `_sub`，但 `subject`/topic 仍是订阅主题。
- `insert` 语句**不要**列 insert_time（走 `DEFAULT now()`）；`_ensure_tables()` 会对已存在表 `ADD COLUMN IF NOT EXISTS` 兜底。
- ⚠️ 加完 `_CHANNELS` 条目必须重启 9001 才真正订阅推送，重启前新表 0 行属正常。

## 步骤 6：自动抓取

文件：`backend/scripts/pstock_auto_fetch.py`。

- 分类常量：`MARKET_FAST`（市场快接口+dark_rank）、`MARKET_BIG`（全市场大包）、`FOCUS`（按股票循环拉）。
- 股票池从 `ps_stock` 表读 `row["ts_code"]`，传给上游前 `.split(".",1)[0]` 还原 6 位裸码（上游只认裸码）。
- 跳过规则：与订阅重复（stock_real/one_stock_real）、上游损坏（stock_transaction_real/dark_rank_history）、dated 回补类（stock_transaction_history）不进定时抓取。
- 新增 FOCUS 接口后，确认按股票循环那段有调用它（参考 minute_real/fund_flow 写法）。

## 步骤 7：菜单/元数据脚本

所有脚本在 `backend/scripts/`，CH 走 HTTP 8123（`user=default&password=wade1010&database=ts_data`），均支持 `--dry-run`。

0. **【新增单/少量接口用这个】`add_ps_new_interfaces.py`**（skill script + `backend/scripts/` 各一份）：只把顶部 `NEW_INTERFACES`（按期望展示顺序）插入菜单，锚定到 `ANCHOR_AFTER` 指定接口之后链式 after，并合并 api_infos.json。复用 `migrate_pstock_to_custom` 的 `make_config`/`upsert_interface`/`upsert_api_info`，**不动历史接口顺序**。`--dry-run` 预览 → 实跑。
1. `migrate_pstock_to_custom.py`：**首次全量**接入用。读 registry + html desc + CH 真实列，建 PandaStock 目录（`数据接口/股票数据/PandaStock`）+ 接口节点，outputs 从表列反推，unique_keys 取排序键，合并 api_infos.json（is_custom=1, source=pandastock, id=c{db_id}）。幂等按 name。⚠️ 它会按 registry 顺序重建所有接口 anchor，新增单接口时不要用。
2. `reorder_pstock_menu.py`：按 html `(group_idx, api_idx)` 重建 anchor 链（首个 start，其余 after 前一个的 full_path）。**anchor_path 必须是 `menu_path + "/" + config.title` 的完整中文路径**，存接口名会失效。⚠️ 硬编码 `WHERE id BETWEEN 30 AND 53`，id≥54 的新接口会被漏掉，新增单接口别跑。
3. `rename_ps_configs.py`：改 `sys_interface_menus.name`（ALTER UPDATE 可以）+ `sys_interface_meta.interface_name`（排序键，只能读旧行→INSERT新→DELETE旧）+ api_infos.json name。mutation 必须 `SETTINGS mutations_sync=2`。

## 步骤 8：文档链接

`fill_ps_doc_urls.py`：解析 html `__apis_data__`，按「去前缀」生成 `ps_接口→函数` 映射，撞名用 `OVERRIDES` 修正，通过 `PUT /api/meta/detail` 写 `doc_url`（API 内部会 invalidate_meta_cache，前端无需重启）。

- **必须同时带 `title`（联合主键）和 `supported_modes`**（当前全为 `http,sdk`），否则会新建空标题行或清空调用模式缓存。
- 目标 URL：`file:///D:/workspace/ts_data/docs/pandastock_local.html#/api/<function>`（用 `DOC_FILE.as_uri()` 生成）。
- 前端 `src/utils/doc-url.ts` 已在 `interface/index.vue` 的 `handleOpenDoc`（更多→接口说明）和 `config/interface-detail.vue` 的「接口链接」列接入；新增接口无需再改前端。

## 步骤 9：重新生成（API）

按顺序触发（本机 curl 加 `--noproxy '*'`）：

```bash
curl -s --noproxy '*' -X POST http://127.0.0.1:9001/api/meta/fill-missing
curl -s --noproxy '*' -X POST http://127.0.0.1:9001/api/meta/batch-update-order-by   # 无需 body，从 api_infos.json 读
curl -s --noproxy '*' -X POST http://127.0.0.1:9001/api/sync/generate-configs
curl -s --noproxy '*' -X POST http://127.0.0.1:9001/api/sync/generate-routes   # 重排菜单后必须
```

- `fill-missing` 会补 `sys_interface_meta`（is_custom=1），其 doc_url 从旧 URL 解析 doc_id；pandastock 的 file:// 链接不受影响（已单独写）。
- `generate-routes` 读 unified tree 生成前端路由；菜单锚点改动后不跑会导致新接口进不了菜单。
- `interface_params.py` 由 `generate-configs` 生成；`pstock.ts` 手写路由需按新接口补 path。

## 步骤 5 补充：板块/指数实时行情（dict-of-code/dict）接入模板

概念/行业板块实时行情这类接口：`code` 是板块指数代码（`880502.SH`/`881071.SH`，**自带后缀**，`to_ts_code()` 原样保留），返回 `dict-of-code/dict`（key=板块代码，value 内含 code/name/价格/涨跌家数等）。get 与 subscribe 成对，字段相同。

**get 版（registry snapshot + 显式 DDL）**：
```python
"ps_concept_real": {
    "title": "获取概念板块实时行情", "subject": "ChConceptCurReal", "mode": "snapshot", "params": [],
    "ddl": ("CREATE TABLE IF NOT EXISTS ts_ps_concept_real ("
            "ts_code String, name String, trade_date Date, trade_time DateTime, time String, "
            "last_close Float64, open Float64, high Float64, close Float64, low Float64, "
            "volume Float64, amount Float64, change Float64, "
            "up_count Int64, down_count Int64, limit_up_count Int64, limit_down_count Int64 "
            ") ENGINE = ReplacingMergeTree ORDER BY (ts_code, trade_time, trade_date) "
            "PARTITION BY toYYYYMM(trade_date)"),
},
```
`fetch_and_store` 链路无需改特殊分支：`response_to_dataframe` 的 dict-of-code/dict 分支会把 key 作为 code，`_apply_interface_fixes` 通用 code→ts_code（原样），`_derive_date_columns` 派生 trade_date/trade_time。**必须把接口加入 `_DATE_REDUNDANT_INTERFACES`** 删冗余 `date` 列（DDL 无 date，否则 insert 报错）；`time` 列 DDL 里有就保留。

**订阅版（panda_subscriber）**：
1. `_CHANNELS` 加 `ts_ps_concept_real_sub`（subject=`chConceptReal`）/`ts_ps_industry_real_sub`（`chIndustryReal`）：DDL 列同 get 版但 `trade_time DateTime64(3)`、`ORDER BY (ts_code, trade_time)`、`PARTITION BY toYYYYMM(trade_time)`；insert 语句列顺序与 DDL 一致。
2. `_msg_to_rows` 加分支（key 即板块代码，遍历 `payload.items()`）：
```python
elif table in ("ts_ps_concept_real_sub", "ts_ps_industry_real_sub"):
    items = payload.items() if isinstance(payload, dict) else []
    for code, m in items:
        if not isinstance(m, dict): continue
        dstr = str(m.get("date") or "")
        trade_dt = _parse_dt(m.get("time"), recv_dt, base_date=dstr)  # date 用消息内日期
        rows.append({
            "ts_code": _to_ts_code(code),
            "trade_time": trade_dt, "trade_date": trade_dt.date(),
            "time": str(m.get("time") or ""), "name": str(m.get("name") or ""),
            # last_close/open/high/close/low/volume/amount/change 用 float 兜底，
            # up_count/down_count/limit_*_count 用 int 兜底（写 num/int 小闭包）
        })
```
3. **重启 9001 后才真正推送**；重启前用 `GET /api/pstock/subscriber/status` 看 channels 是否含新表（不含=未加载）。可用独立进程构造 payload 直调 `_msg_to_rows` + `_CHANNELS[t]["insert"]` 先验证解析与落库链路（测试数据记得清理）。

## 步骤 9 补充：前端手写菜单 pstock.ts（后端接好≠前端可见）

后端 `sys_interface_menus` + `api_infos.json` + `generate-routes` 全做完，新接口仍**不会出现在前端菜单**——因为 PandaStock 菜单是手写路由 `frontend/src/router/modules/pstock.ts`，`gen_routes.py`（步骤 10）只生成 `tushare.ts`。这一步最容易漏。

**层级结构**：其他数据(`/other-data`) > PandaStock(`/other-data/pandastock`) > 三级分组 > 接口菜单项。现有三级分组：个股数据(`stock`)、Level2和大单(`l2`)、订阅数据(`sub`)。

**操作（按文档 `__apis_data__` 的 group name）**：
1. 检查该 group name 是否已有对应三级分组：
   ```bash
   grep -n 'title: "<文档分组名>"' frontend/src/router/modules/pstock.ts
   ```
   **有就复用其 path 前缀，没有才新建分组节点**：
   ```ts
   {
     // 板块数据（对应 pandastock_local.html 的「板块数据」分组）
     path: "/other-data/pandastock/sector",
     name: "PstockGroupSector",
     component: Layout,
     redirect: "/other-data/pandastock/sector/ps_concept_real",  // 指向组内首个接口
     meta: { title: "板块数据", pathId: "other-data-pandastock-sector" },
     children: [ /* 下面 2 的接口菜单项 */ ]
   }
   ```
   插在 PandaStock 的 `children: [...]` 数组末尾（最后一个 `},` 与 `]` 之间）。
2. 每个接口加一个菜单项（`title` 用文档的中文接口名，`interface` 用 `ps_` 接口名）：
   ```ts
   {
     path: "/other-data/pandastock/sector/ps_concept_real",
     name: "PstockSectorConceptReal",
     component: () => import("@/views/product/pandastock/interface.vue"),
     meta: {
       title: "获取概念板块实时行情",
       pathId: "od-ps-pstock-sector-concept-real",
       interface: "ps_concept_real"
     }
   }
   ```
   - **所有接口共用 `interface.vue`**：它从 `route.meta.interface` 读接口名，`/api/pstock/interfaces` 取标题/参数/mode，内置「查询」(读表) + 「立即拉取」(get/dated；`v-if="!isSubscriber"` 自动隐藏订阅版拉取按钮) + 订阅状态/启停/看门狗间隔配置。**不要为每个接口新建页面**。
   - 无参接口（`params: []`）进页面即自动 `doQuery()` 读表；有必填参数则等用户填。
3. 校验 name / pathId 全仓唯一：
   ```bash
   cd frontend
   grep -o 'name: "[^"]*"' src/router/modules/pstock.ts | sort | uniq -d   # 应为空
   grep -o 'pathId: "[^"]*"' src/router/modules/pstock.ts | sort | uniq -d  # 应为空
   ./node_modules/.bin/vue-tsc --noEmit --skipLibCheck                       # 不 build
   ```
4. **浏览器实测**：其他数据 > PandaStock > 新分组 > 接口，进页面自动读表；get 版点「立即拉取」→ 落库 → 表格刷新；订阅版只查表 + 订阅状态（拉取按钮不显示）。

## 步骤 10：同步输出参数 outputs（改了表结构就必须做）

`api_infos.json` 的 `outputs` 是「接口信息 → 输出参数」的**唯一数据源**（`app/services/interface_outputs.py` 读取），同时被这些地方消费，改错会连带出错：

| 消费方 | 用途 |
|---|---|
| `routers/interface_meta.py` / `GET /api/interfaces/<name>/outputs` | 前端输出参数、字段说明 |
| `batch_download_manager` | 拼上游 `fields` 参数（仅 tushare 接口；`ps_` 走 pandastock 不用） |
| `completeness_service` | 推导时间列（Tier 2 `trade_date` → Tier 6 含 time 的列） |
| `interface_meta.detect_meta` | 主键候选（按 priority_cols 匹配 outputs 名） |
| `backup.py` / `ck_upstream_compare` | 备份与上游比对字段 |

**症状**：表结构改过但 outputs 没同步时，输出参数里仍是 `code`（应为 `ts_code`）、缺 `trade_date`/`insert_time`、千档仍是 `levels` 一列、`ps_stock_real_sub` 只有 3 列（实际 24 列）。

**操作**：
```bash
cd backend
python scripts/sync_ps_outputs.py --dry-run            # 预览：新增/移除/改描述
python scripts/sync_ps_outputs.py                      # 实跑（自动备份 api_infos.json.bak.<时间戳>）
python scripts/sync_ps_outputs.py --dry-run            # 复检：应「改动 0 / 跳过 N」
```
脚本规则：列与顺序 = CH `system.columns`；`data_type` 从 CH 类型映射；`desc` 保留旧值（`code` 的旧描述迁移给 `ts_code`，`insert_time` 固定「入库时间」，其余新列给默认描述）；`DROP_LEGACY={code,date,levels,data,sell_file_vol}` 不输出。

**让缓存生效**（必做，否则前端仍显示旧字段）：
- `POST /api/sync/generate-configs` —— 路由已挂 `reload_outputs_cache()`（2026-11-18 新增）；
- 或重启 9001（`_outputs_cache` 是模块级缓存，历史上无 reload 入口）。
- 验证：`curl -s --noproxy '*' http://127.0.0.1:9001/api/interfaces/ps_xxx/outputs | grep -c insert_time` 应 ≥1。
