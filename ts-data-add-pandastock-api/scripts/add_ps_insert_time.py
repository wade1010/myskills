#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给所有实时 PandaStock 表补「入库时间」insert_time 字段并回填老数据。

分类（依据 registry.mode + 表名语义 + 现有列）：
  - 已有 insert_time（5 张）：跳过
  - 非实时（3 张：股票列表/历史大单/历史分笔）：不加
  - 实时且缺字段（23 张）：ADD COLUMN insert_time DateTime64(3) DEFAULT now()
    + 老数据用各表的「数据时间」列回填（1970 零值兜底用 now()）

设计决策：insert_time 只作普通审计列，**不加入 ORDER BY**。
原因：多数表已有 trade_time 在排序键可区分轮次；加入排序键需重建
ts_ps_stock_real_sub(2200万行)/l2_transaction_all(540万行) 等大表，
风险与代价远超「加个入库时间字段」的需求，且会改变去重语义。

用法：
  python scripts/add_ps_insert_time.py --dry-run      # 预览
  python scripts/add_ps_insert_time.py                # 实跑（mutations_sync=2）
  python scripts/add_ps_insert_time.py --only <table>  # 只处理单表
"""
import argparse
import sys
sys.path.insert(0, '.')

from app.core.config import settings
import clickhouse_driver

CH_DB = "ts_data"

# 已有 insert_time：跳过
HAS_INSERT_TIME = {
    "ts_ps_ddx_data_cur_real",
    "ts_ps_l2_data_cur_real",
    "ts_ps_stock_dark_rank",
    "ts_ps_stock_ea_dde",
    "ts_ps_stock_thousand_level_order",
}

# 非实时：不加（股票基础列表 / 历史大单 / 历史分笔）
NOT_REALTIME = {
    "ts_ps_stock",
    "ts_ps_stock_ddx_history",
    "ts_ps_stock_transaction_history",
}

# 实时且缺字段 -> 回填表达式（CH SQL，产出 DateTime64(3)）
# 1970 零值/空值兜底为 now()：if(base > 1971-01-01, base, now())
EPOCH_GUARD = "toDateTime64('1971-01-01 00:00:00', 3)"

def guarded(base: str) -> str:
    return f"if({base} > {EPOCH_GUARD}, {base}, now())"

BACKFILL = {
    # 市场资金流（trade_time DateTime）
    "ts_ps_all_market_l2_fund_flow": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_sh_market_l2_fund_flow": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_sz_market_l2_fund_flow": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_cyb_market_l2_fund_flow": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_kcb_market_l2_fund_flow": guarded("toDateTime64(trade_time, 3)"),
    # 板块实时 get（trade_time DateTime）
    "ts_ps_concept_real": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_industry_real": guarded("toDateTime64(trade_time, 3)"),
    # 板块实时订阅（trade_time DateTime64）
    "ts_ps_concept_real_sub": guarded("trade_time"),
    "ts_ps_industry_real_sub": guarded("trade_time"),
    # 订阅大表（trade_time DateTime64）
    "ts_ps_l2_stock_money_flow_all": guarded("trade_time"),
    "ts_ps_l2_transaction_all": guarded("trade_time"),
    "ts_ps_stock_real_sub": guarded("trade_time"),
    # 个股实时 get（trade_time DateTime）
    "ts_ps_one_stock_real": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_stock_real": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_stock_l2_fund_flow_sa": guarded("toDateTime64(trade_time, 3)"),
    "ts_ps_stock_l2_laster_transactions_sa": guarded("toDateTime64(trade_time, 3)"),
    # 只有 trade_date+String 时分秒 -> 拼接
    "ts_ps_stock_auction_time_line": guarded("toDateTime64(concat(toString(trade_date), ' ', time), 3)"),
    "ts_ps_stock_time_line": guarded("toDateTime64(concat(toString(trade_date), ' ', time), 3)"),
    "ts_ps_stock_big_order": guarded("toDateTime64(concat(toString(trade_date), ' ', ticktime), 3)"),
    # 只有 trade_date（Date）-> 当日起点
    "ts_ps_stock_chip_data": guarded("toDateTime64(trade_date, 3)"),
    "ts_ps_stock_fund_flow": guarded("toDateTime64(trade_date, 3)"),
    # String 完整日期时间
    "ts_ps_stock_minute_real": guarded("toDateTime64(date_time, 3)"),
    # 无任何时间列（2 行）：用加列时刻
    "ts_ps_stock_price_summarize": "now()",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default=None, help="只处理单表（完整表名 ts_ps_xxx）")
    args = ap.parse_args()

    c = clickhouse_driver.Client(host=settings.clickhouse_host, port=settings.clickhouse_port,
                                 database=settings.clickhouse_database,
                                 user=settings.clickhouse_user, password=settings.clickhouse_password)

    all_tables = [r[0] for r in c.execute(
        f"SELECT name FROM system.tables WHERE database='{CH_DB}' AND name LIKE 'ts_ps_%' ORDER BY name"
    )]

    # 实际存在且需要处理的
    targets = []
    skipped_has = []
    skipped_nonrt = []
    for t in all_tables:
        if t in HAS_INSERT_TIME:
            skipped_has.append(t)
            continue
        if t in NOT_REALTIME:
            skipped_nonrt.append(t)
            continue
        if t not in BACKFILL:
            print(f"[WARN] 未分类的实时表（跳过，需人工确认）: {t}")
            continue
        targets.append(t)

    if args.only:
        targets = [t for t in targets if t == args.only]
        if not targets:
            print(f"[ERROR] --only {args.only} 不在待处理列表（可能已有字段/非实时/不存在）")
            sys.exit(1)

    print(f"ts_ps_* 表总数={len(all_tables)}  已有insert_time跳过={len(skipped_has)}  "
          f"非实时跳过={len(skipped_nonrt)}  待处理={len(targets)}")
    print(f"  跳过(已有): {sorted(skipped_has)}")
    print(f"  跳过(非实时): {sorted(skipped_nonrt)}")
    print()

    for t in targets:
        rows = c.execute(f"SELECT count() FROM {CH_DB}.{t}")[0][0]
        print(f"  {t:42s} rows={rows:<10d} backfill={BACKFILL[t]}")

    if args.dry_run:
        print("\n[dry-run] 未写库")
        return

    print("\n=== 开始执行（ADD COLUMN + UPDATE，mutations_sync=2）===")
    for i, t in enumerate(targets, 1):
        # 1) 加列（幂等）
        c.execute(f"ALTER TABLE {CH_DB}.{t} ADD COLUMN IF NOT EXISTS "
                  f"insert_time DateTime64(3) DEFAULT now()")
        # 2) 回填老数据
        c.execute(f"ALTER TABLE {CH_DB}.{t} UPDATE insert_time = {BACKFILL[t]} "
                  f"WHERE 1 SETTINGS mutations_sync=2")
        # 3) 校验零值
        zero = c.execute(f"SELECT count() FROM {CH_DB}.{t} WHERE insert_time = toDateTime64(0, 3)")[0][0]
        sample = c.execute(f"SELECT insert_time FROM {CH_DB}.{t} LIMIT 1")
        print(f"  [{i}/{len(targets)}] {t:42s} OK zero={zero} sample={sample[0][0] if sample else '-'}")

    print("\n[DONE] 全部处理完成")


if __name__ == "__main__":
    main()
