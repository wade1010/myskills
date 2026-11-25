#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增量接入单个/少量 PandaStock 接口（不触碰已接入的历史接口顺序）。

与 migrate_pstock_to_custom.py（全量重建 anchor 链）不同，本脚本：
  - 只处理 NEW_INTERFACES 列出的接口；
  - 锚定到 ANCHOR_AFTER 指定的现有接口之后，按 NEW_INTERFACES 顺序链式 after；
  - 幂等：按 name 判断，已存在则更新 config，不重复插入；
  - outputs 从 CH 真实列反推，desc 从 pandastock_local.html 的 returns.shape 匹配；
  - 合入 api_infos.json。

用法：
  python scripts/add_ps_new_interfaces.py --dry-run
  python scripts/add_ps_new_interfaces.py
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# 复用全量脚本的连接/解析/建配置函数
import migrate_pstock_to_custom as mig  # noqa: E402

# 本次新增接口，按希望展示的顺序（板块数据组：概念订阅/get、行业订阅/get）
NEW_INTERFACES = [
    "ps_concept_real",
    "ps_industry_real",
    "ps_concept_real_sub",
    "ps_industry_real_sub",
]
# 锚点：插入到该现有接口之后（其完整中文路径作 anchor_path）
ANCHOR_AFTER = "ps_stock_real_sub"


def find_full_path(name):
    """取现有接口节点的 menu_path + '/' + title（config.title）作为锚点路径。"""
    rows = mig.ch_rows(
        f"SELECT menu_path, config FROM {mig.CH_DB}.sys_interface_menus FINAL "
        f"WHERE name='{mig.q(name)}' AND interface_type=1"
    )
    if not rows:
        return None
    r = rows[0]
    cfg = r["config"]
    cfg = json.loads(cfg) if isinstance(cfg, str) else cfg
    title = cfg.get("title") or name
    return f"{r['menu_path']}/{title}" if r.get("menu_path") else title


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    registry = mig.load_registry()
    desc_map = mig.load_html_desc()
    anchor_path = find_full_path(ANCHOR_AFTER)
    if not anchor_path:
        raise RuntimeError(f"锚点接口不存在: {ANCHOR_AFTER}")

    print(f"[INFO] 锚点: {ANCHOR_AFTER} -> {anchor_path}")
    menu_rows = mig.ch_rows(
        f"SELECT id FROM {mig.CH_DB}.sys_interface_menus FINAL "
        f"WHERE name='{mig.q(mig.MENU_NAME)}' AND interface_type=0"
    )
    if not menu_rows:
        raise RuntimeError("PandaStock 目录不存在，请先跑 migrate_pstock_to_custom.py")
    menu_id = int(menu_rows[0]["id"])

    plan = []
    for name in NEW_INTERFACES:
        meta = registry.get(name)
        if not meta:
            print(f"[SKIP] registry 无此接口: {name}")
            continue
        table = "ts_" + name
        cols = mig.table_columns(table)
        if not cols:
            print(f"[SKIP] 无物理表: {name}")
            continue
        sk = mig.table_sorting_key(table)
        cfg = mig.make_config(name, meta, cols, sk, desc_map.get(meta.get("subject", ""), {}))
        plan.append((name, meta, cfg))

    print(f"[INFO] 待接入: {len(plan)} 个")
    for name, meta, cfg in plan:
        print(f"  {name:28s} {meta['subject']:20s} {len(cfg['outputs'])}列 unique_keys={cfg.get('unique_keys')}")
    if args.dry_run:
        print("[dry-run] 未写库")
        return

    prev_path = anchor_path
    for name, meta, cfg in plan:
        db_id, created = mig.upsert_interface(menu_id, name, cfg, prev_path, position=2)
        print(f"  [{'NEW' if created else 'UPD'}] {name:28s} db_id={db_id} anchor={prev_path}")
        prev_path = f"{mig.MENU_PATH}/{cfg['title']}"
        mig.upsert_api_info(mig.to_api_info(name, cfg, db_id))

    print("[DONE] 已写入菜单节点与 api_infos.json。后续触发：")
    print("  POST /api/meta/fill-missing")
    print("  POST /api/meta/batch-update-order-by")
    print("  POST /api/sync/generate-configs")
    print("  POST /api/sync/generate-routes")


if __name__ == "__main__":
    main()
