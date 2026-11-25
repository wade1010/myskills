"""按 CH 真实表结构重建 PandaStock 接口的 outputs（api_infos.json）

背景：
  - outputs 是「接口信息 → 输出参数」的唯一数据源（app/services/interface_outputs.py 读 api_infos.json）。
  - 历史改造（code→ts_code、加 trade_date/trade_time/insert_time、千档展开 lv_*、订阅表全字段化）
    只改了物理表，没同步 outputs，导致 28 个 ps_ 接口全部与表不一致。

规则：
  - 列与顺序 = CH 表结构（OPTIONAL 排除项见 SKIP）
  - data_type 从 CH 类型映射；Array(...) 原样保留
  - desc 优先沿用旧 outputs 里同名/可迁移的中文描述，新增列给默认描述
  - 特殊：code 的旧 desc 迁移给 ts_code；insert_time → 「入库时间」

用法：
  python scripts/sync_ps_outputs.py --dry-run
  python scripts/sync_ps_outputs.py
"""
import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, '.')

from app.core.config import settings  # noqa: E402
import clickhouse_driver  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
API_INFOS = ROOT / "assets" / "api_infos.json"
CH_DB = "ts_data"
PREFIX = "ps_"

# 面向用户的默认描述（新列没有旧描述时用）
DEFAULT_DESC = {
    "ts_code": "股票/板块代码（Tushare 格式）",
    "trade_date": "交易日",
    "trade_time": "数据时间",
    "time": "时间",
    "insert_time": "入库时间",
    "name": "名称",
}

# 旧 outputs 里已被物理表替代、不该再出现在输出参数里的列
# （code 由 ts_code 取代；time/date 是市场资金流的冗余列；levels/data 已展开/替换）
DROP_LEGACY = {"code", "date", "levels", "data", "sell_file_vol"}


def ch_type_to_data_type(t: str) -> str:
    """CH 列类型 → outputs.data_type"""
    s = str(t).strip()
    if s.startswith("Nullable(") and s.endswith(")"):
        s = s[len("Nullable("):-1]
    if s.startswith("LowCardinality(") and s.endswith(")"):
        s = s[len("LowCardinality("):-1]
    return s


def get_client():
    return clickhouse_driver.Client(
        host=settings.clickhouse_host, port=settings.clickhouse_port,
        database=settings.clickhouse_database, user=settings.clickhouse_user,
        password=settings.clickhouse_password,
    )


def build_outputs(client, table: str, old_outputs):
    cols = client.execute(
        f"SELECT name, type FROM system.columns WHERE database='{CH_DB}' AND table='{table}' ORDER BY position"
    )
    old_by_name = {o.get("name", ""): o for o in old_outputs}
    legacy_code_desc = (old_by_name.get("code") or {}).get("desc") or ""

    result = []
    for col, ctype in cols:
        if col in DROP_LEGACY:
            continue
        prev = old_by_name.get(col) or {}
        desc = (prev.get("desc") or "").strip()

        # code 的旧描述迁移给 ts_code
        if not desc and col == "ts_code" and legacy_code_desc:
            desc = legacy_code_desc
        if not desc:
            desc = DEFAULT_DESC.get(col, "")

        result.append({
            "name": col,
            "data_type": ch_type_to_data_type(ctype),
            "desc": desc,
        })
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", help="只处理某个接口名，如 ps_concept_real")
    args = ap.parse_args()

    client = get_client()
    apis = json.loads(API_INFOS.read_text(encoding="utf-8"))
    tables = {r[0] for r in client.execute(
        f"SELECT name FROM system.tables WHERE database='{CH_DB}' AND name LIKE 'ts_{PREFIX}%'"
    )}

    changed, skipped, missing = [], [], []
    for api in apis:
        name = str(api.get("name") or "")
        if not name.startswith(PREFIX):
            continue
        if args.only and name != args.only:
            continue
        table = f"ts_{name}"
        if table not in tables:
            missing.append(name)
            continue

        old = api.get("outputs") or []
        new = build_outputs(client, table, old)
        old_names = [o.get("name") for o in old]
        new_names = [o.get("name") for o in new]
        if old_names == new_names:
            # 名字一致仍可能 data_type/desc 需更新
            old_norm = [(o.get("name"), o.get("data_type"), (o.get("desc") or "")) for o in old]
            new_norm = [(o.get("name"), o.get("data_type"), (o.get("desc") or "")) for o in new]
            if old_norm == new_norm:
                skipped.append(name)
                continue

        print(f"[改] {name:30s} {len(old):2d} → {len(new):2d} 列")
        added = [x for x in new_names if x not in old_names]
        removed = [x for x in old_names if x not in new_names]
        if added:
            print(f"      新增: {added}")
        if removed:
            print(f"      移除: {removed}")
        # 描述被改的
        for o_n, o_d in [(o.get("name"), (o.get("desc") or "")) for o in old]:
            n_d = next((x["desc"] for x in new if x["name"] == o_n), None)
            if n_d is not None and n_d != o_d:
                print(f"      改描述 {o_n}: {o_d!r} → {n_d!r}")
        api["outputs"] = new
        changed.append(name)

    print(f"\n合计: 改动 {len(changed)} / 跳过(已一致) {len(skipped)} / 无表 {len(missing)}")
    if missing:
        print(f"无物理表(未处理): {missing}")

    if args.dry_run:
        print("\n[dry-run] 未写入文件")
        return

    if not changed:
        print("无需写入")
        return

    backup = API_INFOS.with_suffix(f".json.bak.{datetime.now():%Y%m%d_%H%M%S}")
    shutil.copy2(API_INFOS, backup)
    print(f"已备份: {backup.name}")

    API_INFOS.write_text(json.dumps(apis, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {API_INFOS}")


if __name__ == "__main__":
    main()
