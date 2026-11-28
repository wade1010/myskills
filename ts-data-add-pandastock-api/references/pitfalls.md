# 踩过的坑、环境约束与校验

## 高频坑（按致命程度）

| 坑 | 现象 | 正解 |
|---|---|---|
| 排序键列 `ALTER UPDATE` | `sys_interface_meta.interface_name` 改名报 Code 500 | 读旧行→INSERT 新行→DELETE 旧行；`mutations_sync=2` |
| CK 排序列改名 | 老表换 code→ts_code 报 Code 524 | `_new` 表：CREATE AS SELECT → 校验 → DROP 旧 → RENAME |
| ReplacingMergeTree 去重键 | 快照盘中多轮被合并成一条 | 排序键含 `insert_time`；普通表不支持 FINAL(181) |
| 分时表派生 trade_time | `No such column trade_time` | time_line/auction 跳过派生，排序键用 time |
| 暗盘榜派生 date | `No such column date` | 派生后删冗余 date |
| 无时间接口写 1970 | trade_date=1970-01-01 | 补当天 trade_date 集合 |
| ddx_history 脏数据 | code 列出现 `2026-11-13.SZ` | 迁移时 `toDate(code)`；旧数据无代码丢弃 |
| `dtype != object` 判数值 | `Code 53 Type mismatch: ts_code not float` | 用 `is_numeric_dtype`（infer_string 下字符串是 str） |
| 改名误删新行 | meta 新行被删 | 恢复备份；先 INSERT 后 DELETE，WHERE 用旧名 |
| mutation 异步 | 返回成功仍见旧行 | `settings={"mutations_sync": 2}` |
| doc_url 写入副作用 | 只传 doc_url 会清空 supported_modes / 建空标题行 | 带 title + supported_modes 走 `/api/meta/detail` |
| file:// 链接打不开 | 点「接口说明」没反应 | 前端 resolveDocUrl → `/pandastock_local.html#/api/xxx`，文档镜像到 public/ |
| 菜单锚点失效 | 新接口不显示/顺序乱 | anchor_path 存完整中文路径，链式 after；跑 generate-routes |
| anchor_path 存接口名 | 顺序靠 db_id 蒙 | 存 `menu_path + "/" + title` |
| **排序键只有 `ts_code`** | 表行数 ≈ 股票数（241 行/240 只），分钟/价位数据被去重 | 排序键补明细维度（`date_time`/`price`）；时间列不在动态候选里就写显式 `ddl` |
| **主键残留 `code`** | meta.order_by / unique_keys 是 `['code']`，表里已是 `ts_code` | 以 `system.tables.sorting_key` 为准三层对齐（见下节） |
| **sync-unique-keys 返回 0** | 直改 CH 后调 sync 无更新 | 进程内 `_meta_cache` 未失效：先调 `POST /api/meta/<接口>` 刷缓存再 sync |
| **反向覆盖主键** | 跑 `batch-update-order-by` 把错误主键写回 | 它是 `api_infos → meta` 方向，只在 api_infos 才正确时用 |

## 环境与授权约束

- 本机代理 7890：curl 本机 9001/8999/10001 必须 `--noproxy '*'`，否则假 502（os error 10061）。
- CH 直连：192.168.1.88:8123（HTTP，user=default）+ `D:/ProgramData/anaconda3/python.exe`（带 numpy/pandas/clickhouse_driver；workbuddy 自带 python 无依赖）。用法 `cd backend && <anaconda-python> -c "..."` 并 `sys.path.insert(0,'.')`。
- 后端 9001：`uvicorn app.main:app --host 0.0.0.0 --port 9001`，**当前无 --reload**（2026-11-18 实测 PID 不变）；改后端代码要老板重启才生效，别断言「等 10 秒生效」。历史上有过 debugpy+reload 生效的版本，先 `netstat -ano | grep :9001` 看 PID 与启动命令再判断。
- 前端 10001 是 vite dev server，`public/` 改动即时生效；typecheck 用 `./node_modules/.bin/vue-tsc --noEmit --skipLibCheck`，基线约 53 个既有错误，改动文件应 0 新增；不擅自 build。
- **绝不手动起停服务**（禁 launcher/vite/pnpm dev/kill/占端口）；**绝不整仓 git stash**（用 `git stash push -- <文件>`）；**绝不擅自 git commit/push**。
- 老板在并行编辑：连续改大文件每改一处立刻 grep 校验；Edit 多行块缩进逐行核对。
- `py_compile` 吃旧 `.pyc`：用 `ast.parse`；改 typing 注解后 `python -c "import app.x"`。
- 静默失败的链路必须有把错误透传给用户的路径（配置写回校验）。

## 校验命令

```bash
# 1. 表结构：无 code 列、ts_code 格式正确
cd backend && "D:/ProgramData/anaconda3/python.exe" -c "
import sys; sys.path.insert(0,'.')
from app.core.config import settings
import clickhouse_driver
c=clickhouse_driver.Client(host=settings.clickhouse_host,port=settings.clickhouse_port,
  database=settings.clickhouse_database,user=settings.clickhouse_user,password=settings.clickhouse_password)
rows=c.execute(\"SELECT name FROM system.columns WHERE database='ts_data' AND table='ts_ps_新接口'\")
print('code列残留:', 'code' in [r[0] for r in rows])
"

# 2. meta / 菜单 / api_infos / doc_url 四层齐全
curl -s --noproxy '*' http://127.0.0.1:9001/api/meta | python -c "
import sys,json; d=json.load(sys.stdin)
rows=d if isinstance(d,list) else d.get('data',[])
for x in rows:
  if str(x.get('interface_name','')).startswith('ps_'):
    print(x['interface_name'], x.get('doc_url'))
"

# 3. 前端页面加载：更多→接口说明 打开新标签是 /pandastock_local.html#/api/xxx
curl -s --noproxy '*' -o /dev/null -w '%{http_code} %{size_download}\n' \
  http://127.0.0.1:10001/pandastock_local.html   # 期望 200 / ~3.8M
```

端到端脚本 `scripts/verify_ps_onboarding.py` 一次检查上述各项，支持 `--interface ps_xxx` 单接口与全量扫描。

⚠️ 全量扫描会报几个**历史遗留**接口（表存在但从未接入菜单/meta，如 `ps_stock_price_summarize`、`ps_stock_l2_laster_transactions_sa`）——这是项目真实状态，不是脚本 bug。新增接口只需用 `--interface ps_新接口` 确认单接口全 OK 即可；全量 FAIL 数作为基线，别为了清零去动历史接口。

## 冒烟 fetch/query

```python
# 后端拉一次（确认落库）
from app.services import pstock_service
print(pstock_service.fetch_and_store("ps_新接口"))
print(pstock_service.query("ps_新接口", page=1, page_size=5))
```

观察：行数 > 0、ts_code 后缀正确、trade_date 非 1970、快照表有多轮 insert_time、千档/订阅数组列有值。自动抓取脚本 `python scripts/pstock_auto_fetch.py` 跑一轮看日志无报错。

## 2026-11-18 新增板块接口踩坑（概念/行业板块实时行情）

| 坑 | 现象 | 正解 |
|---|---|---|
| 显式 DDL 无 `date` 但响应带 date | `No such column date`（insert_df 按 `df.columns` 拼 INSERT） | 接口加入 `_DATE_REDUNDANT_INTERFACES` 让 `_derive_date_columns` 删 date；`time` 要保留就写进 DDL |
| 板块代码被当裸码 | 误补成 `880502.SZ` | 板块/指数 code 自带 `.SH`，`to_ts_code()` 遇 `.` 原样返回，别改规则 |
| `reorder_pstock_menu.py` 硬编码 id 段 | 新增接口 id≥54 不被重排 | 新增单接口改用 `add_ps_new_interfaces.py` 增量锚定，别跑全量 reorder |
| get/subscribe 撞名漏配 OVERRIDES | `fill_ps_doc_urls` 把订阅版映射到 get 函数或 unresolved 拒写 | 每对撞名接口在 `OVERRIDES` 各加一条（`ps_xxx`→get、`ps_xxx_sub`→subscribe） |
| 新增订阅通道不生效 | 新表 0 行、subscriber status 的 channels 无新表 | 后端 9001 无热重载，新增 `_CHANNELS` 必须老板重启才推送；代码就绪≠生效，别误判失败 |
| 测订阅落库留脏数据 | 手工 payload 写进真实表 | 测试后立即 `ALTER TABLE ... DELETE WHERE ts_code='测试码' SETTINGS mutations_sync=2` |

**板块接口验收要点**：get 版 `fetch_and_store` 后查表（17 列无冗余 date、排序键含 trade_time、ts_code 全 `.SH`、trade_date 非 1970）；连续两次 fetch（间隔≥1s）出现多个 trade_time = 多轮快照未被覆盖；订阅版独立进程构造 payload 验 `_msg_to_rows` 解析（trade_date 取消息内 date）。

## 2026-11-24+ 前端菜单链路变更：接口路由由 generate-routes 生成

| 坑 | 现象 | 正解 |
|---|---|---|
| 还按旧流程手写 `pstock.ts` 接口菜单 | 写完下次 `generate-routes` 就被覆盖；或手工路由根本不生效 | `pstock.ts` 现只保留配置 / 订阅 / 拉取配置 / 数据比对四个管理页（`pstock.ts:66-67`）；`ps_*` 接口路由由 `gen_routes.py` 从 `sys_interface_menus` 合并进 `tushare.ts`，必须跑 `POST /api/sync/generate-routes` |
| 以为「后端有接口 = 前端菜单可见」 | `/api/meta` 能看到接口但「数据接口 > PandaStock」里没有 | 库表节点齐备 + `generate-routes` 生成 + 浏览器 Ctrl+F5（路由模块改动 vite 不热更新）；生成后 `grep 'interface: "ps_xxx"' frontend/src/router/modules/tushare.ts` 验证 |
| 为每个接口另写前端页面 | 重复代码、查询/拉取/订阅状态各写一遍 | 所有接口共用 `@/views/tushare/interface/index.vue`，按 `route.meta.interface` 动态渲染（`index.vue:1351`）；标题/参数从 `/api/pstock/interfaces`、输出列从 `/api/interfaces/<name>/outputs` 读取。不要新建页面 |
| 给订阅接口点「更新数据」 | 后端直接 400 | 没有 `isSubscriber` 隐藏逻辑；订阅类由常驻订阅服务落库，前端只查表 + 订阅状态 |
| 前端改动后 build | 违反老板约束（不擅自 build） | 只跑 `vue-tsc --noEmit --skipLibCheck`；本项目基线 53 条既有错误，只要本次文件 0 新增即可 |

**验收闭环（后端 + 前端两层）**：后端 `verify_ps_onboarding.py` 单接口 OK + `POST /api/pstock/<接口>/fetch`（get 版，返回 rows/table）落库成功；前端生成路由后 `tushare.ts` 含新 `ps_*` 接口，浏览器实测「数据接口 > PandaStock > 新分组 > 接口」自动读表，非订阅接口点「更新数据」落库，订阅接口点拉取会 400。两层都过才算接入完成——**只做后端不算完**。

## 2026-11-18 漏配记录：outputs（输出参数）与建表 DDL 的 insert_time

| 坑 | 现象 | 正解 |
|---|---|---|
| 只加物理列、没同步 `api_infos.json` 的 `outputs` | 「接口信息 → 输出参数」看不到 `insert_time`，甚至仍显示早已删除的 `code`/`date`/`levels`/`data`；`ps_stock_real_sub` outputs 只有 3 列而表已 24 列 | 跑 `scripts/sync_ps_outputs.py` 以 CH 真实列重建 outputs；**改表结构就必须同步 outputs**（它同时是批量下载 fields、完整性检查、主键探测的依据） |
| outputs 改完前端不更新 | json 明明改了，`/api/interfaces/<name>/outputs` 仍返回旧字段 | `interface_outputs._outputs_cache` 是进程内缓存且历史上**没有 reload 入口**；已在 `generate_configs_api` 挂 `reload_outputs_cache()`，改完跑 `POST /api/sync/generate-configs`；该改动上线前只能重启 9001 |
| 只对已存在表 `ALTER ADD insert_time` | 表一旦重建（换表名/迁移/`ensure_table` 新建）该列消失 | 建表 DDL 必须自带 `insert_time DateTime64(3) DEFAULT now()`：registry 显式 `ddl`、`panda_subscriber._CHANNELS` 的 ddl 都要写；`pstock_service.ensure_table` 与 `PandaSubscriber._ensure_tables` 已加 `ADD COLUMN IF NOT EXISTS` 兜底（`_NO_INSERT_TIME_TABLES` 排除股票列表/历史大单/历史分笔） |
| 担心 insert_time 干扰完整性检查的时间列推导 | Tier 6 取「第一个含 time 的 outputs 列」，可能选到 insert_time | 不会：`insert_time` 在 CH 列顺序里排最后，`trade_date`（Tier 2）或 `trade_time` 都排在它前面；快照表无其它时间列时选中 insert_time 恰好正确 |

**验收**：`scripts/sync_ps_outputs.py --dry-run` 应输出「改动 0 / 跳过 N」（幂等）；`verify_ps_onboarding.py` 已内置 outputs 与表列 diff，应 0 问题。

## 2026-11-18 新接口 insert_time 的四个高频漏点

| 漏点 | 现象 | 正解 |
|---|---|---|
| registry `ddl` 末尾没写 insert_time | 显式建表没有该列；虽有 `_ensure_insert_time_column()` 兜底，但只 ALTER 已存在表，换表名/迁移后仍会丢 | 落点 1：显式 DDL 里写死 `insert_time DateTime64(3) DEFAULT now()` |
| `_CHANNELS` 的 ddl 没写 | 订阅表无「入库时间」，推送落库后也查不到 | 落点 2：`_CHANNELS` ddl 同样写死 |
| 非实时接口没登记 `_NO_INSERT_TIME_TABLES` | 股票列表/历史大单/历史分笔被兜底加上不该有的列 | 落点 3：登记白名单（判定见 SKILL「决策树」：`dated`/纯历史 → 不加） |
| 拿 `mode` 当「是否实时」的依据 | `ps_stock`（股票列表）、`ps_stock_ddx_history`（历史大单）都标 `snapshot` → 误判成实时；反过来「个股资金流」「个股分时图」「千档」「Level2 逐笔」这些真实时接口标题不含「实时」→ 误判成非实时 | 口径只有两条：**标题含「实时」→ 直接加**；**不含 → 看证据（有 `trade_time`/`time`、每次拉当前时点）→ 像实时必须先问老板**；明确历史/列表才不加并登记名单。代码层 `_should_ensure_insert_time()` 已对「标题含实时」强制加列 |
| 加了列没同步 outputs | 表里有列，页面「输出参数」没有，列头显示英文 `insert_time` 而非「入库时间」 | 落点 4：跑 `sync_ps_outputs.py`，再让缓存失效 |

**「表里有列但页面看不到 insert_time」排查顺序**（2026-11-18 实测案例）：

1. 打 `POST /api/data/<接口>/query` 看返回里有没有 `insert_time` —— **有就说明数据侧没问题，别去改代码**。
2. 查 `GET /api/interfaces/<接口>/outputs` 有没有这列 —— 没有就是 outputs 没同步或 `_outputs_cache` 未失效（跑 `sync_ps_outputs.py` → `POST /api/sync/generate-configs`；9001 无 `--reload` 时只能重启）。
3. 还看不到 → 前端**标签页缓存**：通用数据页（`views/tushare/interface/index.vue`）的列来自上一次查询的 `Object.keys(data[0])`，`tabSwitchRefresh` 默认 false → `onMounted` 从 sessionStorage `tab_columns_<fullPath>` 恢复旧快照，且 KeepAlive 切 tab 不重跑。点一次「查询数据」即可刷新；`insert_time` 在**最后一列**，需要横向滚动。

## 2026-11-18 全量修复记录：接口主键 ↔ 表 ORDER BY

老板口径：**接口的主键设置必须和每张表 DDL 里的 `ORDER BY` 保持一致，全部检查一遍，不一样就改。**

扫描结果（31 张 `ts_ps_*` 表）：**22 张不一致**，其中 19 张是「meta 和 unique_keys 都还残留旧 `code`」，3 张是「元数据/接口定义直接缺失」。根因统一是历史 `code→ts_code` 改名、加 `insert_time` 时只改了表、没回头改元数据。非 `ps_` 接口（282 个）全部一致，无问题。

| 现象 | 数量 | 处理 |
|---|---|---|
| `meta.order_by` / `unique_keys` = `['code', ...]` | 19 | 全部改为表真实排序键（`ts_code` / 加 `insert_time` / 加 `seq`,`time`,`ticktime`,`prices` 等） |
| `sys_interface_meta` 无记录 | 3 | 补记录（ps_stock / ps_stock_l2_laster_transactions_sa / ps_stock_price_summarize） |
| `api_infos.json` 无条目 | 3 | 补条目（id 沿用菜单 id：`c62`/`c64`/`c65`），再跑 `sync_ps_outputs.py` 生成 outputs |

**顺带发现并修复的两张表（DDL 本身错，不是配置漂移）**：

- `ts_ps_stock_minute_real`：`ORDER BY (ts_code)`，时间列叫 `date_time`，而动态建表只认 `trade_time/trade_date/time/insert_time` → 同股票所有分钟被去重成一条（**241 行 / 240 只股票**）。重建为 `ORDER BY (ts_code, date_time)`，并在 registry 写死显式 `ddl`。
- `ts_ps_stock_price_summarize`：无任何时间列 → 动态建表退化成 `ORDER BY (ts_code)`，同股票多个价位被去重（**2 行 / 1 只股票**）。重建为 `ORDER BY (ts_code, price)` + 显式 `ddl`。
- 附带把 `pstock_service.ensure_table()` 的时间列候选补上 `date_time`（原来漏，导致这类接口无论重跑多少次都会建出窄排序键）。
- 重建手法：`SHOW CREATE TABLE` 取原列定义 → 只替换 `ORDER BY` → 建 `_new` 表 → `INSERT SELECT` → `RENAME TABLE 旧 TO 旧_old, 新 TO 旧`。旧表（`_old` 后缀）保留以便回滚，数据量极小可随时删。
- 验证：同一 `ts_code` 插 3 个不同 `date_time`，`count()` = 3（旧表会是 1）；`_old` 表已清理测试行。

**方向纪律**：`表 ORDER BY → sys_interface_meta.order_by → api_infos.unique_keys`。`POST /api/meta/batch-update-order-by` 是**反向**（api_infos → meta），只在 api_infos 才是对的场景用，日常流程别调它，否则会把旧值写回去。

最终 `verify_ps_onboarding.py` 全量：**32 个接口 0 问题**（1 个无表跳过）。
