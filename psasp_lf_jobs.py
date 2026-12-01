#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PSASP 7.4 一键生成「方案 1 + 大方式潮流 作业_1 + 小方式潮流 作业_2」及其独立快照表
================================================================================

原理（基于 PSASP 7.4 MyISAM 实测逆向）:
  1. 写入方案表 cdb_schemeinf (SchName='1') 与 cdb_schemecont (GrpName='BASIC')
  2. 写入潮流作业表 lf_case (Case_No=1 '作业_1', Case_No=2 '作业_2', SCHEME='1', CALCULATE=0)
  3. 从本工程预置的 36 张 *_0.{frm,MYD,MYI} 空模板克隆出全部 *_1 与 *_2 表
  4. 分别写入 9 张核心快照表 (ls_area/zone/pstation/bus/node, ls2/ls3/ls5/ls6):
       - *_1 (作业_1): 应用大方式改值 JSON 的发电机/负荷参数
       - *_2 (作业_2): 应用小方式改值 JSON 的发电机/负荷参数
  5. 调用 myisamchk -rq 重建索引并用 -e -s 校验完整性

用法:
  预演:
      python psasp_lf_jobs.py --db "D:\\test_db\\Test_LF\\db" --big output/DEMO/json/DEMO_大方式_改值.json --small output/DEMO/json/DEMO_小方式_改值.json
  正式写入:
      python psasp_lf_jobs.py --db "D:\\test_db\\Test_LF\\db" --big ... --small ... --yes
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psasp_jobs as pj  # noqa: E402

ZERO_CONN_MAP = {"NO": 0, "IG": 1, "JG": 2, "IJ": 3}
MODE_ENUM = {"Slack": 0, "PQ": 1, "PV": -1, "PV-PQ": -2, "PQ-PV": -3}

# 字段别名兼容（对齐 psasp_calc 导出的大/小方式改值 JSON）
GEN_ALIAS = {
    "P": "Pg", "Q": "Qg", "电压": "V0", "电压幅值": "V0", "相角": "Angle", "电压相角": "Angle",
    "节点类型": "Mode_Ctrl", "有效": "Valid", "单位": "Unit",
    "同步机模型": "Gen_Model", "Xd'": "Xdp", "Xd''": "Xdpp",
    "额定容量MVA": "Rate_MVA", "额定功率MW": "Rate_MW",
}
LOAD_ALIAS = {
    "P": "Pl", "Q": "Ql", "电压": "V0", "电压幅值": "V0", "相角": "Angle", "电压相角": "Angle",
    "有效": "Valid", "有效标记": "Valid", "单位": "Unit", "单位标记": "Unit",
}


def _apply_overrides(rows, overrides, alias_map, enum_map=None):
    """在内存中把改值 JSON（如大方式/小方式）叠加到元件记录副本上，不改动原表。"""
    if not overrides:
        return [dict(r) for r in rows]
    out = []
    for r in rows:
        nr = dict(r)
        ov = overrides.get(nr.get("ID_Name"))
        if isinstance(ov, dict):
            for k, v in ov.items():
                if v is None or v == "":
                    continue
                col = alias_map.get(k, k)
                if enum_map and col in enum_map and str(v).strip() in enum_map[col]:
                    v = enum_map[col][str(v).strip()]
                if col in nr:
                    nr[col] = v
        out.append(nr)
    return out


def _copy_matching(src_row, dst_cols, extra=None):
    vals = {}
    for col in dst_cols:
        if col in src_row:
            vals[col] = src_row[col]
    if extra:
        vals.update(extra)
    return vals


def _clone_zero_tables(db, case_no):
    """将本工程所有 *_0.{frm,MYD,MYI} 模板表克隆为 *_<case_no>（36 张）。"""
    cloned = []
    for frm in sorted(db.glob("*_0.frm")):
        stem = frm.stem  # e.g. ls_bus_0 or lfr_bus_r_0
        if not stem.endswith("_0"):
            continue
        dst_base = stem[:-2] + f"_{case_no}"
        for ext in (".frm", ".MYD", ".MYI"):
            src = db / (stem + ext)
            dst = db / (dst_base + ext)
            if src.exists():
                shutil.copy2(src, dst)
        # 确保克隆出来的初始表为空（0 字节）
        (db / f"{dst_base}.MYD").write_bytes(b"")
        cloned.append(dst_base)
    return cloned


def _populate_snapshot(db, case_no, base_tables, gen_rows, load_rows):
    """向 ls_*_<case_no> 9 张核心快照表写入完整定长记录。返回已写入的表名列表。"""
    written = []

    # 1. ls_area
    tname = f"ls_area_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = [pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i}), hdr_hex="ff")
            for i, r in enumerate(base_tables["cdb_areas"], 1)]
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 2. ls_zone
    tname = f"ls_zone_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = [pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i}), hdr_hex="ff")
            for i, r in enumerate(base_tables["cdb_zone"], 1)]
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 3. ls_pstation (PS_No = cdb_pstation.ID)
    tname = f"ls_pstation_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    ps_map = {}
    recs = []
    for i, r in enumerate(base_tables["cdb_pstation"], 1):
        ps_no = r.get("ID", i)
        ps_map[r.get("PS_Name", "")] = ps_no
        recs.append(pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i, "PS_No": ps_no}), hdr_hex="ff"))
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 4. ls_bus (PS_No = ps_map[PS_Name])
    tname = f"ls_bus_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = []
    for i, r in enumerate(base_tables["cdb_bus"], 1):
        ps_no = ps_map.get(r.get("PS_Name", ""), 1)
        recs.append(pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i, "PS_No": ps_no}), hdr_hex="ff"))
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 5. ls_node (IsPhyBus = cdb_node.ISPhyBus)
    tname = f"ls_node_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = []
    for i, r in enumerate(base_tables["cdb_node"], 1):
        extra = {"ID": i, "IsPhyBus": r.get("ISPhyBus", r.get("IsPhyBus", 0))}
        recs.append(pj.pack_record(rl, cols, _copy_matching(r, cols, extra), hdr_hex="ff"))
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 6. ls2 (交流线, NType = 1)
    tname = f"ls2_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = [pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i, "NType": 1}), hdr_hex="ff")
            for i, r in enumerate(base_tables["cdb_acline"], 1)]
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 7. ls3 (双绕组变压器, Ang_Shift=0.0, NType=1, ZCtype from Zero_Conn)
    tname = f"ls3_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = []
    for i, r in enumerate(base_tables["cdb_trans_2w"], 1):
        zc = ZERO_CONN_MAP.get(str(r.get("Zero_Conn", "JG")).strip().upper(), 2)
        extra = {"ID": i, "Ang_Shift": 0.0, "NType": 1, "ZCtype": zc}
        recs.append(pj.pack_record(rl, cols, _copy_matching(r, cols, extra), hdr_hex="ff"))
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 8. ls5 (发电机, 31 列全同名直拷)
    tname = f"ls5_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = [pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i}), hdr_hex="ff")
            for i, r in enumerate(gen_rows, 1)]
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    # 9. ls6 (负荷, ID_No = cdb_load.No_Load)
    tname = f"ls6_{case_no}"
    rl, cols = pj.parse_frm(db / f"{tname}.frm")
    recs = [pj.pack_record(rl, cols, _copy_matching(r, cols, {"ID": i, "ID_No": r.get("No_Load", 0)}), hdr_hex="ff")
            for i, r in enumerate(load_rows, 1)]
    (db / f"{tname}.MYD").write_bytes(b"".join(recs))
    written.append(tname)

    return written


def run_lf_jobs(db, big_json=None, small_json=None,
                big_name="作业_1", small_name="作业_2", scheme_name="1",
                write=False, force=False, myisamchk_exe=None, port=None, backup_root=None):
    db = Path(db)
    for req in ("cdb_bus.MYD", "cdb_acline.MYD", "cdb_generat.MYD", "cdb_load.MYD", "lf_case.MYD", "ls_bus_0.frm"):
        if not (db / req).exists():
            print(f"[x] 工程 db 缺少必需文件: {req}")
            return 2

    myisamchk = Path(myisamchk_exe) if myisamchk_exe else pj.find_myisamchk()
    if not myisamchk or not myisamchk.exists():
        print("[x] 找不到 myisamchk.exe，无法重建 MyISAM 索引。")
        return 5

    big_ov = json.loads(Path(big_json).read_text(encoding="utf-8-sig")) if big_json else {}
    small_ov = json.loads(Path(small_json).read_text(encoding="utf-8-sig")) if small_json else {}

    base_tables = {}
    for tbl in ("cdb_areas", "cdb_zone", "cdb_pstation", "cdb_bus", "cdb_node",
                "cdb_acline", "cdb_trans_2w", "cdb_generat", "cdb_load"):
        _, _, rows = pj.read_table(db, tbl)
        base_tables[tbl] = rows

    gen_big = _apply_overrides(base_tables["cdb_generat"], big_ov, GEN_ALIAS, {"Mode_Ctrl": MODE_ENUM})
    load_big = _apply_overrides(base_tables["cdb_load"], big_ov, LOAD_ALIAS)
    gen_small = _apply_overrides(base_tables["cdb_generat"], small_ov, GEN_ALIAS, {"Mode_Ctrl": MODE_ENUM})
    load_small = _apply_overrides(base_tables["cdb_load"], small_ov, LOAD_ALIAS)

    n_zero = len(list(db.glob("*_0.frm")))
    print(f"目标工程库 : {db}")
    print(f"方案配置   : 方案 '{scheme_name}' (绑定 BASIC)")
    print(f"潮流作业 1 : {big_name} (Case_No=1, 大方式) — 发电机 {sum(1 for g in gen_big if g.get('Valid',1))} 台在线, 负荷 {len(load_big)} 个")
    print(f"潮流作业 2 : {small_name} (Case_No=2, 小方式) — 发电机 {sum(1 for g in gen_small if g.get('Valid',1))} 台在线, 负荷 {len(load_small)} 个")
    print(f"快照表模板 : 检测到 {n_zero} 张 *_0.frm，将克隆为 *_1 与 *_2 共 {n_zero * 2} 张表")

    if not write:
        print("\n这是预演（dry-run），未改动任何文件。确认后加 --yes 执行。")
        return 0

    if not force:
        pr = pj.psasp_running()
        if pr is not False:
            print("[x] PSASP.exe 正在运行或无法确认已关闭，已拒绝写入。")
            return 3
        if pj.port_open(port) is True:
            print("[x] MySQL 服务仍在监听，请先 net stop mysql_psasp。")
            return 4

    # 备份元表
    meta_tables = ["cdb_schemeinf", "cdb_schemecont", "lf_case"]
    root = Path(backup_root) if backup_root else ROOT / "backups"
    bak_dir = root / f"before_lfjobs_{time.strftime('%Y%m%d_%H%M%S')}"
    bak_dir.mkdir(parents=True, exist_ok=True)
    for t in meta_tables:
        for ext in (".frm", ".MYD", ".MYI"):
            src = db / f"{t}{ext}"
            if src.exists():
                shutil.copy2(src, bak_dir / src.name)
    print(f"\n[*] 已备份元表到: {bak_dir}")

    # 1. 写 cdb_schemeinf & cdb_schemecont
    rl, cols = pj.parse_frm(db / "cdb_schemeinf.frm")
    (db / "cdb_schemeinf.MYD").write_bytes(
        pj.pack_record(rl, cols, {"ID": 1, "SchName": scheme_name, "NumGrp": 1, "Note": ""}, hdr_hex="ff")
    )
    rl, cols = pj.parse_frm(db / "cdb_schemecont.frm")
    (db / "cdb_schemecont.MYD").write_bytes(
        pj.pack_record(rl, cols, {"IDSch": 1, "GrpName": "BASIC", "Nlever": 1}, hdr_hex="ff")
    )

    # 2. 写 lf_case (保留 Row 0 模板 + 作业_1 + 作业_2)
    rl, cols, lf_existing = pj.read_table(db, "lf_case")
    tmpl_raw = lf_existing[0]["__raw__"] if lf_existing else None
    lf_rows = []
    if tmpl_raw and lf_existing[0].get("Case_No", 0) == 0:
        lf_rows.append(tmpl_raw)
    else:
        lf_rows.append(pj.pack_record(rl, cols, {
            "ID": 1, "Case_No": 0, "Case_Name": "", "SCHEME": "",
            "Vmax": 1.15, "Vmin": 0.95, "Tolerance": 0.0001, "Method": 1, "Iteration": 50,
        }, hdr_hex="fd"))
    now_d = time.strftime("%Y/%m/%d")
    now_t = time.strftime("%H:%M:%S")
    for rec_id, cno, cname in ((2, 1, big_name), (3, 2, small_name)):
        lf_rows.append(pj.pack_record(rl, cols, {
            "ID": rec_id, "Case_No": cno, "Case_Name": cname, "SCHEME": scheme_name,
            "Vmax": 1.15, "Vmin": 0.95, "Tolerance": 0.0001, "Method": 1, "Iteration": 50,
            "CALCULATE": 1, "CAL_Date": now_d, "CAL_Time": now_t,
        }, template=tmpl_raw, hdr_hex="fd"))
    (db / "lf_case.MYD").write_bytes(b"".join(lf_rows))

    # 3. 克隆 *_0 -> *_1, *_2 并填充 9 张核心快照表
    cloned_1 = _clone_zero_tables(db, 1)
    cloned_2 = _clone_zero_tables(db, 2)
    written_1 = _populate_snapshot(db, 1, base_tables, gen_big, load_big)
    written_2 = _populate_snapshot(db, 2, base_tables, gen_small, load_small)

    # 4. 重建全部索引并扩展校验（必须用 -r 而非 -rq，当 .MYD 长度变化时 -rq 会导致 .MYI 标记 crashed）
    to_rebuild = meta_tables + cloned_1 + cloned_2
    print(f"[*] 正在用 myisamchk -r 重建 {len(to_rebuild)} 张表索引 ...")
    for t in to_rebuild:
        r = subprocess.run([str(myisamchk), "-r", str(db / f"{t}.MYI")], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"[x] {t} 索引重建失败:\n{r.stderr}")
            return 6
    print(f"[*] 正在用 myisamchk -e -s 校验 {len(to_rebuild)} 张表完整性 ...")
    for t in meta_tables + written_1 + written_2:
        r = subprocess.run([str(myisamchk), "-e", "-s", str(db / f"{t}.MYI")], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"[x] {t} 校验失败:\n{r.stderr}")
            return 6

    print(f"[√] 方案 '{scheme_name}' + {big_name}(大方式) + {small_name}(小方式) 共 {len(to_rebuild)} 张表写入并校验通过！")
    print("    打开 PSASP 后直接点「计算」即可连跑大/小方式潮流（不要点“刷新”）。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="PSASP 7.4 一键生成方案 + 大/小方式潮流作业与独立快照")
    ap.add_argument("--db", required=True, help="目标工程 db 目录")
    ap.add_argument("--big", help="大方式改值 JSON（可选，不传则沿用当前 BASIC）")
    ap.add_argument("--small", help="小方式改值 JSON")
    ap.add_argument("--big-name", default="作业_1")
    ap.add_argument("--small-name", default="作业_2")
    ap.add_argument("--scheme", default="1")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--force", action="store_true", help="跳过环境检查（仅用于离线副本测试）")
    args = ap.parse_args()
    return run_lf_jobs(args.db, big_json=args.big, small_json=args.small,
                       big_name=args.big_name, small_name=args.small_name,
                       scheme_name=args.scheme, write=args.yes, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
