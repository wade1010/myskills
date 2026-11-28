# 命名规则与完整映射表

## 命名规则

文档 `frontend/public/pandastock_local.html` 的 `<script type="application/json" id="__apis_data__">` 是权威源，分组顺序、函数名、参数、返回字段都从这里取。

- 文档函数 `get_ch_xxx` / `subscribe_ch_xxx` → 接口名 `ps_xxx`（去掉前缀）。
- 物理表 = `ts_` + 接口名 = `ts_ps_xxx`。
- `subject` = 文档里的 `topic`（NATS 请求主题），大小写照抄文档，如 `ChStockCurReal`、`chStockList`。
- **撞名**：`get_ch_stock_real` 与 `subscribe_ch_stock_real` 去前缀后都叫 `ps_stock_real`。约定 get 版占用 `ps_stock_real`，订阅版加 `_sub` → `ps_stock_real_sub`。其他撞名（如 concept_real/industry_real/market_real/etf_real/sa_*_real）在文档里存在但**未接入**，若将来接入同样按「get 占 ps_xxx、subscribe 占 ps_xxx_sub」处理。
- `subject` 保持不变（不是新名），映射只改接口名与表名，`subject` 是上游协议字段。

## 完整映射表（旧 pstock_ → 新 ps_，来自 `.ps_key_mapping.json`）

| 旧名 | 新接口名 | 主题/说明 |
|---|---|---|
| pstock_stock_list | ps_stock | 股票列表（未纳入菜单 EXCLUDE） |
| pstock_stock_real | ps_stock_real | get_ch_stock_real |
| pstock_stock_real_one | ps_one_stock_real | 单只快照 |
| pstock_stock_minute_real | ps_stock_minute_real | 分钟K线 |
| pstock_stock_tran_real | ps_stock_transaction_real | 上游损坏，enabled=False |
| pstock_stock_transaction_history | ps_stock_transaction_history | 历史分笔，dated |
| pstock_stock_fund_flow | ps_stock_fund_flow | 个股资金流 |
| pstock_stock_timeline | ps_stock_time_line | 个股分时图 |
| pstock_stock_auction_timeline | ps_stock_auction_time_line | 竞价分时 |
| pstock_l2_real | ps_l2_data_cur_real | L2 全市场大包 |
| pstock_ddx_real | ps_ddx_data_cur_real | DDE 全市场大包 |
| pstock_stock_ddx_history | ps_stock_ddx_history | 历史大单 |
| pstock_l2_thousand_level | ps_stock_thousand_level_order | 千档 Nested |
| pstock_stock_l2_fund_flow | ps_stock_l2_fund_flow_sa | 个股L2资金流 |
| pstock_l2_laster_tran | ps_stock_l2_laster_transactions_sa | 最新逐笔 |
| pstock_flow_market | ps_all_market_l2_fund_flow | 市场资金流 |
| pstock_flow_sh | ps_sh_market_l2_fund_flow | 上证资金流 |
| pstock_flow_sz | ps_sz_market_l2_fund_flow | 深证资金流 |
| pstock_flow_cyb | ps_cyb_market_l2_fund_flow | 创业板资金流 |
| pstock_flow_kcb | ps_kcb_market_l2_fund_flow | 科创板资金流 |
| pstock_l2_bigorder | ps_stock_big_order | 大单明细 |
| pstock_l2_price_sum | ps_stock_price_summarize | 分价成交 |
| pstock_dark_rank | ps_stock_dark_rank | 实时暗盘 |
| pstock_dark_rank_history | ps_stock_dark_rank_history | 历史暗盘 |
| pstock_stock_ddx | ps_stock_ea_dde | EA-DDE |
| pstock_stock_chip | ps_stock_chip_data | 筹码峰 |
| pstock_l2_transaction | ps_l2_transaction_all | 订阅逐笔 |
| pstock_l2_depth | ps_l2_stock_money_flow_all | 订阅十档 |
| pstock_stock_real_sub | ps_stock_real_sub | 订阅快照（撞名 _sub） |
| （新）get_ch_concept_real | ps_concept_real | 概念板块实时行情（板块码 .SH，get） |
| （新）subscribe_ch_concept_real | ps_concept_real_sub | 概念板块实时行情（订阅，撞名 _sub） |
| （新）get_ch_industry_real | ps_industry_real | 行业板块实时行情（板块码 .SH，get） |
| （新）subscribe_ch_industry_real | ps_industry_real_sub | 行业板块实时行情（订阅，撞名 _sub） |

## 菜单分组顺序（reorder_pstock_menu.py 的目标顺序）

按 `__apis_data__` 的 `(group_idx, api_idx)` 排序，接入的是其中 3 个分组：

1. **Level2和大单**（15 个）：l2_data_cur_real → ddx_data_cur_real → ddx_history → thousand_level_order → l2_fund_flow_sa → l2_laster_transactions_sa → 5 个市场资金流 → big_order → price_summarize → dark_rank → dark_rank_history → ea_dde → chip_data
2. **个股数据**（8 个）：one_stock_real → minute_real → transaction_history → fund_flow → time_line → auction_time_line 等
3. **A数据源**（1 个）：l2_stock_money_flow_all（订阅）

完整顺序以脚本 `--dry-run` 输出为准，不要手写。

## 文档链接映射

`doc_url` 目标是 `file:///D:/workspace/ts_data/frontend/public/pandastock_local.html#/api/<文档函数名>`（前端 `resolveDocUrl()` 会转成同源链接）。⚠️ `fill_ps_doc_urls.py` 当前 `DOC_FILE` 仍硬编码 `docs/pandastock_local.html`（文件已不存在），实跑前先改为 `frontend/public/...`。常规映射由脚本自动从文档函数去前缀生成；例外写到 `OVERRIDES`：

```python
OVERRIDES = {
    "ps_stock_real": "get_ch_stock_real",        # 撞名：get 版
    "ps_stock_real_sub": "subscribe_ch_stock_real",  # 撞名：订阅版
    # 板块实时行情（2026-11-18 接入，同样成对撞名）
    "ps_concept_real": "get_ch_concept_real",
    "ps_concept_real_sub": "subscribe_ch_concept_real",
    "ps_industry_real": "get_ch_industry_real",
    "ps_industry_real_sub": "subscribe_ch_industry_real",
}
```
⚠️ **每接入一对 get/subscribe 撞名接口，都要在 OVERRIDES 各加一条**：否则订阅版 `ps_xxx_sub` 去前缀得 `ps_xxx`（撞名时被 get 抢占），脚本会 unresolved 拒写或把订阅版链接指错到 get 函数。

前端 `src/utils/doc-url.ts` 的 `resolveDocUrl()` 把 `file://...#/api/xxx` 转成同源 `/pandastock_local.html#/api/xxx`；文档已镜像到 `frontend/public/pandastock_local.html`，dev(10001) 与构建产物都能访问。非 `file://` 链接原样返回，不影响 tushare 官方文档。
