#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验 PandaStock 接口接入 ts_data 的一致性。

检查四层是否齐全且规范：
  1. 物理表 ts_ps_xxx 存在、无残留 code 列、ts_code 格式、排序键含 ts_code/时间列、
     实时表含 insert_time（入库时间，非实时表须登记 _NO_INSERT_TIME_TABLES）
  2. sys_interface_meta 有该接口且 doc_url 指向 pandastock_local.html 锚点
  3. sys_interface_menus 有该接口节点（anchor_path 为完整中文路径）
  4. api_infos.json 有该接口条目（is_custom=1, source=pandastock）
  5. 前端 public 文档镜像存在

用法（在 backend 目录运行，用带依赖的 python）：
  cd D:/workspace/ts_data/backend
  D:/ProgramData/anaconda3/python.exe <此脚本> --interface ps_l2_data_cur_real
  D:/ProgramData/anaconda3/python.exe <此脚本>            # 全量扫 registry 里启用的接口

纯标准库 + clickhouse_driver（可选，缺则跳过 DB 检查并提示）。
"""
import argparse
import ast
import json
import re
import sys
import urllib.request
from pathlib import Path

# 从脚本位置反推项目根：skill 脚本不在项目内，需显式传 --project 或设环境变量
DEFAULT_PROJECT = Path("D:/workspace/ts_data")
CH_HTTP = "http://192.168.1.88:8123/"
CH_PARAMS = "user=default&password=wade1010&database=ts_data"

TSCODE_RE = re.compile(r"^\d{6}\.(SZ|SH|BJ)$")
DOC_PREFIX = "file:///D:/workspace/ts_data/frontend/public/pandastock_local.html#/api/"
OLD_DOC_PREFIX = "file:///D:/workspace/ts_data/docs/pandastock_local.html#/api/"


def ch_rows(sql):
    req = urllib.request.Request(
        CH_HTTP + "?" + CH_PARAMS, data=(sql + " FORMAT JSONEachRow").encode("utf-8"), method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        out = resp.read().decode("utf-8")
    return [json.loads(line) for line in out.strip().splitlines() if line.strip()]


def parse_sorting_key(raw):
    """把 system.tables.sorting_key 解析成列名列表（剥掉外层括号与 toYYYYMM() 之类函数）。"""
    s = str(raw or "").strip()
    if not s or s.upper() == "TUPLE":
        return []
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    out = []
    for part in s.split(","):
        p = part.strip()
        m = re.match(r"^\w+\((.*)\)$", p)
        if m:
            p = m.group(1).strip()
        p = p.strip('`"\'')
        if p:
            out.append(p)
    return out


def load_registry(project):
    # 2026-11-23：改用 import（ast.literal_eval 处理不了 registry 里模板 .replace() 调用）
    import sys as _sys
    backend = str(project / "backend")
    if backend not in _sys.path:
        _sys.path.insert(0, backend)
    from app.services.panda_client import PSTOCK_REGISTRY
    return dict(PSTOCK_REGISTRY)


def load_api_infos(project):
    p = project / "backend/assets/api_infos.json"
    return {a.get("name"): a for a in json.loads(p.read_text(encoding="utf-8"))}


def load_no_insert_time_tables(project):
    """解析 pstock_service._NO_INSERT_TIME_TABLES（非实时表白名单，不加 insert_time）"""
    src = (project / "backend/app/services/pstock_service.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "_NO_INSERT_TIME_TABLES"):
            try:
                return set(ast.literal_eval(node.value))
            except Exception:
                return set()
    return set()


def check_one(name, meta, infos, fail, skipped, no_insert_time=None):
    table = "ts_" + name
    problems = []
    no_insert_time = no_insert_time or set()

    # 1. 表 + 列 + 排序键
    col_rows = ch_rows(
        f"SELECT name, type FROM system.columns WHERE database='ts_data' AND table='{table}' ORDER BY position"
    )
    if not col_rows:
        # 表不存在 = 历史未接入（如 stock_transaction_real/dark_rank_history），不算接入缺陷
        print(f"[SKIP] {name} ({table}) 物理表不存在，未接入")
        skipped.append(name)
        return
    col_names = [r["name"] for r in col_rows]
    col_types = {r["name"]: str(r.get("type", "")) for r in col_rows}

    # 1a. 实时表必须带 insert_time（入库时间）；非实时表必须在 _NO_INSERT_TIME_TABLES 白名单里
    title = str((meta or {}).get("title", ""))
    if "insert_time" in col_names:
        if not col_types["insert_time"].startswith("DateTime"):
            problems.append(f"insert_time 类型异常: {col_types['insert_time']}（应 DateTime64(3)）")
    elif table not in no_insert_time:
        problems.append(
            "实时表缺 insert_time（入库时间）——新增实时接口必须带 "
            "insert_time DateTime64(3) DEFAULT now()；确属非实时表请登记到 "
            "pstock_service._NO_INSERT_TIME_TABLES"
        )
    # 口径一致性：标题含「实时」的接口不该出现在排除名单里（代码会强制加列，名单等于失效）
    if table in no_insert_time and "实时" in title:
        problems.append(
            f"口径矛盾：标题「{title}」含「实时」却被登记在 _NO_INSERT_TIME_TABLES，"
            "应从名单移除（代码层已按标题强制加列）"
        )
    if "code" in col_names:
        problems.append("残留 code 列（应统一 ts_code）")
    # 市场整体/榜单类接口本就无 ts_code（排序键按 trade_date/time），不强制要求
    sk = ch_rows(
        f"SELECT sorting_key FROM system.tables WHERE database='ts_data' AND name='{table}'"
    )
    raw_sk = (sk[0].get("sorting_key", "") if sk else "")
    sorting = str(raw_sk).lower()
    table_keys = parse_sorting_key(raw_sk)
    if "ts_code" not in sorting and "trade" not in sorting and "insert_time" not in sorting:
        problems.append(f"排序键可疑: {sorting!r}")
    # 1c. 排序键宽度：只有 ts_code 时，若表里还有明细维度列（分钟/时点/价位），同代码多行会被去重
    if table_keys == ["ts_code"]:
        detail_cols = [c for c in ("date_time", "trade_time", "time", "price", "prices") if c in col_names]
        if detail_cols:
            problems.append(
                f"排序键只有 ts_code，但表含明细维度 {detail_cols} → 同代码多行会被 "
                "ReplacingMergeTree 去重成一条（排序键应补上该维度列）"
            )
    # 抽样 ts_code 格式（仅对有该列的表）
    if "ts_code" in col_names:
        sample = ch_rows(f"SELECT ts_code FROM ts_data.{table} WHERE ts_code != '' LIMIT 50")
        bad = [r["ts_code"] for r in sample
               if not TSCODE_RE.match(str(r["ts_code"]))]
        if bad:
            problems.append(f"ts_code 格式异常样本: {bad[:3]}")

    # 2. meta
    meta_rows = ch_rows(
        f"SELECT interface_name, title, doc_url, is_custom, order_by FROM ts_data.sys_interface_meta FINAL "
        f"WHERE interface_name='{name}' LIMIT 1"
    )
    if not meta_rows:
        problems.append("sys_interface_meta 无记录")
    else:
        r = meta_rows[0]
        if not str(r.get("doc_url", "")).startswith((DOC_PREFIX, OLD_DOC_PREFIX)):
            problems.append(f"doc_url 未指向 pandastock 锚点: {r.get('doc_url')!r}")

    # 2b. 接口主键必须与表 ORDER BY 逐列一致（meta.order_by 与 api_infos.unique_keys 都要对齐）
    if table_keys:
        try:
            meta_keys = json.loads(json.dumps(meta_rows[0].get("order_by"))) if meta_rows else None
            if isinstance(meta_keys, str):
                meta_keys = json.loads(meta_keys.replace("'", '"'))
        except Exception:
            meta_keys = None
        if meta_keys is not None and list(meta_keys) != table_keys:
            problems.append(f"meta.order_by {meta_keys} ≠ 表 ORDER BY {table_keys}")
        uk = ((infos or {}).get(name) or {}).get("unique_keys") or []
        if list(uk) != table_keys:
            problems.append(f"api_infos.unique_keys {uk} ≠ 表 ORDER BY {table_keys}")

    # 3. 菜单
    menu_rows = ch_rows(
        f"SELECT id, name, anchor_path, config FROM ts_data.sys_interface_menus FINAL "
        f"WHERE name='{name}' AND interface_type=1 LIMIT 1"
    )
    if not menu_rows:
        problems.append("sys_interface_menus 无接口节点")
    else:
        anchor = str(menu_rows[0].get("anchor_path", ""))
        if anchor and "/" not in anchor:
            problems.append(f"anchor_path 不是完整中文路径: {anchor!r}")

    # 4. api_infos
    entry = infos.get(name)
    if not entry:
        problems.append("api_infos.json 无条目")
    else:
        if entry.get("is_custom") != 1 or entry.get("source") != "pandastock":
            problems.append("api_infos.json is_custom/source 不正确")
        # 4b. outputs 必须与 CH 真实表结构一致（「接口信息 → 输出参数」唯一数据源）
        #     重建过表结构（code→ts_code、加 insert_time、千档展开）却忘同步 outputs 时，这里会报出来
        outs = [o.get("name") for o in (entry.get("outputs") or [])]
        miss = [c for c in col_names if c not in outs]
        extra = [c for c in outs if c not in col_names]
        if miss:
            problems.append(f"outputs 缺表列: {miss[:8]}")
        if extra:
            problems.append(f"outputs 含表外列: {extra[:8]}")

    status = "OK" if not problems else "FAIL"
    print(f"[{status}] {name} ({table})")
    for p in problems:
        print(f"        - {p}")
        fail.append((name, p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interface", help="只检查单个接口名，如 ps_l2_data_cur_real")
    ap.add_argument("--project", default=str(DEFAULT_PROJECT), help="项目根目录")
    args = ap.parse_args()
    project = Path(args.project)

    doc_file = project / "frontend/public/pandastock_local.html"
    if not doc_file.is_file():
        print(f"[FAIL] 前端文档镜像缺失: {doc_file}")
        sys.exit(1)
    print(f"[OK] 前端文档镜像存在: {doc_file.stat().st_size} bytes")

    registry = load_registry(project)
    infos = load_api_infos(project)
    no_insert_time = load_no_insert_time_tables(project)
    targets = ([args.interface] if args.interface else
               [n for n, m in registry.items() if m.get("enabled", True)])

    fail, skipped = [], []
    for name in targets:
        check_one(name, registry.get(name, {}), infos, fail, skipped, no_insert_time)

    print(f"\n检查 {len(targets)} 个接口，问题 {len(fail)} 条，未接入(跳过) {len(skipped)} 个。")
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
