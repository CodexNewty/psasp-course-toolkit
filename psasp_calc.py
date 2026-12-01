#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PSASP 7.4 课程设计通用参数自动计算、CSV 导出与建模蓝图生成工具
==============================================================

用法:
    python psasp_calc.py cases/case_DEMO.json
    python psasp_calc.py cases/case_DEMO.json --out output/DEMO

产出:
    1. <case_id>_参数计算总表.md       —— 全部公式、标幺值归算结果、大/小方式参数汇总
    2. csv/bus.csv                    —— 对接 psasp_data.py bus apply
    3. csv/acline.csv                 —— 对接 psasp_data.py acline apply
    4. csv/t2w.csv                    —— 对接 psasp_data.py t2w apply
    5. csv/generat_big.csv            —— 大方式发电机（含 Model 0 归算参数）
    6. csv/generat_small.csv          —— 小方式发电机（含 Valid=0/1 停开机状态）
    7. csv/load_big.csv               —— 大方式负荷
    8. csv/load_small.csv             —— 小方式负荷
    9. apply_big_mode.bat             —— 一键注入大方式全部 5 张表（支持预演/--yes）
   10. apply_small_mode.bat           —— 一键切换小方式（仅更新 load + generat）
   11. <case_id>_PSASP建模参考图.png   —— 高清拓扑蓝图（含元件命名、I->J方向与故障点标注）
"""

import argparse
import csv
import json
import math
from pathlib import Path

DEFAULT_PSASP_DATA = r"%~dp0..\..\psasp_data.py"


def fmt(val, dec=6):
    return f"{val:.{dec}f}"


def compute_all(cfg):
    base = cfg["base"]
    SB = float(base["SB_MVA"])
    UB_HV = float(base["UB_HV_kV"])
    UB_LV = float(base["UB_LV_kV"])
    freq = float(base.get("freq_Hz", 50.0))

    ZB = (UB_HV ** 2) / SB
    YB = 1.0 / ZB

    # 1. Buses
    buses_out = []
    for b in cfg["buses"]:
        base_kv = UB_HV if b["level"] == "HV" else UB_LV
        buses_out.append({
            "Bus_Name": b["name"],
            "station": b.get("station", ""),
            "level": b["level"],
            "Zone_No": 0,
            "Base_kV": base_kv,
            "Vmax_kV": 0.0,
            "Vmin_kV": 0.0,
            "BusType": 0,
            "pos": b.get("pos", [0.5, 0.5]),
        })

    # 2. AC Lines
    lt = cfg["line_type"]
    b1_s_km = 2.0 * math.pi * freq * lt["c1_uF_per_km"] * 1e-6
    b0_s_km = 2.0 * math.pi * freq * lt["c0_uF_per_km"] * 1e-6
    lines_out = []
    corridors_summary = []
    for cor in cfg["corridors"]:
        L = float(cor["length_km"])
        R1 = lt["r1_ohm_per_km"] * L / ZB
        X1 = lt["x1_ohm_per_km"] * L / ZB
        B1_half = b1_s_km * L * ZB / 2.0
        R0 = lt["r0_ohm_per_km"] * L / ZB
        X0 = lt["x0_ohm_per_km"] * L / ZB
        B0_half = b0_s_km * L * ZB / 2.0

        corridors_summary.append({
            "prefix": cor["prefix"],
            "i_bus": cor["i_bus"],
            "j_bus": cor["j_bus"],
            "length_km": L,
            "circuits": int(cor.get("circuits", 2)),
            "R1": R1, "X1": X1, "B1_Half": B1_half,
            "R0": R0, "X0": X0, "B0_Half": B0_half,
            "fault_mark": cor.get("fault_mark", ""),
        })
        n_cir = int(cor.get("circuits", 2))
        for k in range(1, n_cir + 1):
            name = f"{cor['prefix']}_{k}" if n_cir > 1 else cor["prefix"]
            lines_out.append({
                "ID_Name": name,
                "GrpName": "BASIC",
                "I_Name": cor["i_bus"],
                "J_Name": cor["j_bus"],
                "Unit": 1,
                "R1": R1, "X1": X1, "B1_Half": B1_half,
                "R0": R0, "X0": X0, "B0_Half": B0_half,
                "Rate_Ka": float(lt["rate_kA"]),
                "Up_Limit": float(lt.get("up_limit_pct", 100.0)),
                "Length_Km": L,
                "Valid": 1,
            })

    # 3. Transformers (2-winding)
    t2w_out = []
    for tr in cfg["transformers"]:
        S_nt = float(tr["S_rated_MVA"])
        Vs = float(tr["Vs_pct"])
        X1 = (Vs / 100.0) * (SB / S_nt)
        U_lv = float(tr["U_LV_kV"])
        U_hv_tap = float(tr["U_HV_nom_kV"]) * (1.0 + float(tr["tap_pct"]) / 100.0)
        k_hv_pu = U_hv_tap / UB_HV
        k_lv_pu = U_lv / UB_LV
        # PSASP 7.4 实测验证：双绕组变压器 Tk = (U_J_tap/U_BJ) / (U_I_tap/U_BI)（Tk > 1 时抬高 J 侧电压）
        i_is_lv = tr.get("i_conn", "D").strip().upper() == "D"
        Tk_psasp = (k_hv_pu / k_lv_pu) if i_is_lv else (k_lv_pu / k_hv_pu)

        t2w_out.append({
            "ID_Name": tr["name"],
            "GrpName": "BASIC",
            "I_Name": tr["i_bus"],
            "J_Name": tr["j_bus"],
            "Valid": 1,
            "I_Conn": tr["i_conn"],
            "J_Conn": tr["j_conn"],
            "Unit": 1,
            "R1": 0.0,
            "X1": X1,
            "Gm": 0.0,
            "Bm": 0.0,
            "Tk": Tk_psasp,
            "Tk_hv_ratio": k_hv_pu,
            "U_hv_tap_kV": U_hv_tap,
            "tap_pct": float(tr["tap_pct"]),
            "Rate_MVA": S_nt,
            "Up_Limit": float(tr.get("up_limit_pct", 100.0)),
            "Zero_Conn": tr["zero_conn"],
            "R0": 0.0,
            "X0": X1,
            "Gm0": 0.0,
            "Bm0": 0.0,
        })

    # 4. Loads (Big & Small)
    min_k = float(cfg["loads"]["min_load_factor"])
    loads_big, loads_small = [], []
    sum_p_big = sum_q_big = sum_p_small = sum_q_small = 0.0
    for ld in cfg["loads"]["items"]:
        p_big = float(ld["P_max_MW"])
        q_big = float(ld["Q_max_Mvar"])
        p_sm = p_big * min_k
        q_sm = q_big * min_k
        sum_p_big += p_big
        sum_q_big += q_big
        sum_p_small += p_sm
        sum_q_small += q_sm
        loads_big.append({
            "ID_Name": ld["name"], "GrpName": "BASIC", "Node_Name": ld["bus"],
            "Unit": 1, "Pl": p_big / SB, "Ql": q_big / SB,
            "P_MW": p_big, "Q_Mvar": q_big,
            "V0": 1.0, "Angle": 0.0, "Valid": 1,
        })
        loads_small.append({
            "ID_Name": ld["name"], "GrpName": "BASIC", "Node_Name": ld["bus"],
            "Unit": 1, "Pl": p_sm / SB, "Ql": q_sm / SB,
            "P_MW": p_sm, "Q_Mvar": q_sm,
            "V0": 1.0, "Angle": 0.0, "Valid": 1,
        })

    # 5. Generators (Big & Small)
    sl = cfg["slack"]
    slack_row = {
        "ID_Name": sl["name"], "GrpName": "BASIC", "Node_Name": sl["bus"],
        "Mode_Ctrl": "Slack", "Unit": 1,
        "Pg": 0.0, "Qg": 0.0, "V0": float(sl["V0_pu"]), "Angle": float(sl["Angle_deg"]),
        "Qmax": 0.0, "Qmin": 0.0, "Pmax": 0.0, "Pmin": 0.0,
        "Valid": 1, "Gen_Model": 0,
        "Xdp": float(sl["Xdp_pu"]), "Xdpp": float(sl["Xdpp_pu"]),
        "X2": float(sl["X2_pu"]), "Tj": float(sl["Tj_s"]),
        "Rate_MVA": SB, "Rate_MW": 0.0,
        "P_gross_MW": 0.0, "P_net_MW": 0.0, "S_rated_MVA": SB,
    }
    gens_big = [dict(slack_row)]
    gens_small = [dict(slack_row)]

    res_r = float(cfg["generators"]["reserve_ratio"])
    aux_r = float(cfg["generators"]["aux_power_ratio"])
    total_gen_big = 0.0
    total_gen_small = 0.0

    for g in cfg["generators"]["units"]:
        Pn = float(g["P_rated_MW"])
        cosphi = float(g["cos_phi"])
        Sn = Pn / cosphi
        p_gross = Pn * (1.0 - res_r)
        p_net = p_gross * (1.0 - aux_r)
        pg_pu = p_net / SB

        xd_100 = float(g["Xd"]) * (SB / Sn)
        xdp_100 = float(g["Xdp"]) * (SB / Sn)
        xdpp_100 = float(g["Xdpp"]) * (SB / Sn)
        xq_100 = float(g["Xq"]) * (SB / Sn)
        x2_100 = float(g["X2"]) * (SB / Sn)
        tj_100 = float(g["Tj_s"]) * (Sn / SB)

        base_row = {
            "ID_Name": g["name"], "GrpName": "BASIC", "Node_Name": g["bus"],
            "Mode_Ctrl": "PV", "Unit": 1,
            "Pg": pg_pu, "Qg": 0.0,
            "V0": float(g.get("V0_pu", 1.0)), "Angle": 0.0,
            "Qmax": 0.0, "Qmin": 0.0,
            "Pmax": float(g["Pmax_MW"]) / SB, "Pmin": float(g["Pmin_MW"]) / SB,
            "Gen_Model": 0,
            "Xdp": xdp_100, "Xdpp": xdpp_100, "X2": x2_100, "Tj": tj_100,
            "Xd_100": xd_100, "Xq_100": xq_100,
            "Rate_MVA": SB, "Rate_MW": 0.0,
            "P_rated_MW": Pn, "S_rated_MVA": Sn,
            "P_gross_MW": p_gross, "P_net_MW": p_net,
        }
        rb = dict(base_row, Valid=1 if g.get("online_big", True) else 0)
        rs = dict(base_row, Valid=1 if g.get("online_small", False) else 0)
        if rb["Valid"]:
            total_gen_big += p_net
        if rs["Valid"]:
            total_gen_small += p_net
        gens_big.append(rb)
        gens_small.append(rs)

    return {
        "SB": SB, "UB_HV": UB_HV, "UB_LV": UB_LV, "freq": freq,
        "ZB": ZB, "YB": YB, "b1_s_km": b1_s_km, "b0_s_km": b0_s_km,
        "buses": buses_out,
        "corridors": corridors_summary,
        "lines": lines_out,
        "t2w": t2w_out,
        "loads_big": loads_big, "loads_small": loads_small,
        "sum_load_big": (sum_p_big, sum_q_big),
        "sum_load_small": (sum_p_small, sum_q_small),
        "gens_big": gens_big, "gens_small": gens_small,
        "total_gen_big": total_gen_big, "total_gen_small": total_gen_small,
    }


def write_csv(path, headers, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        w.writerows(rows)


def export_csvs(res, out_dir):
    csv_dir = out_dir / "csv"
    csv_dir.mkdir(parents=True, exist_ok=True)

    # 1. bus.csv
    write_csv(
        csv_dir / "bus.csv",
        ["母线名", "分区号", "基准电压kV", "电压上限kV", "电压下限kV", "母线类型"],
        [[b["Bus_Name"], b["Zone_No"], fmt(b["Base_kV"], 4),
          fmt(b["Vmax_kV"], 4), fmt(b["Vmin_kV"], 4), b["BusType"]]
         for b in res["buses"]],
    )

    # 2. acline.csv
    write_csv(
        csv_dir / "acline.csv",
        ["名称", "数据组", "I侧节点", "J侧节点", "单位",
         "R1", "X1", "B1/2", "R0", "X0", "B0/2",
         "额定容量kA", "上限%", "长度km", "有效"],
        [[l["ID_Name"], l["GrpName"], l["I_Name"], l["J_Name"], l["Unit"],
          fmt(l["R1"], 6), fmt(l["X1"], 6), fmt(l["B1_Half"], 6),
          fmt(l["R0"], 6), fmt(l["X0"], 6), fmt(l["B0_Half"], 6),
          fmt(l["Rate_Ka"], 5), fmt(l["Up_Limit"], 2),
          fmt(l["Length_Km"], 3), l["Valid"]]
         for l in res["lines"]],
    )

    # 3. t2w.csv
    write_csv(
        csv_dir / "t2w.csv",
        ["变压器名称", "数据组", "I侧节点", "J侧节点", "有效",
         "I侧接线", "J侧接线", "单位", "R1", "X1", "Gm", "Bm",
         "变比Tk", "额定容量MVA", "上限%", "零序接线", "R0", "X0", "Gm0", "Bm0"],
        [[t["ID_Name"], t["GrpName"], t["I_Name"], t["J_Name"], t["Valid"],
          t["I_Conn"], t["J_Conn"], t["Unit"],
          fmt(t["R1"], 6), fmt(t["X1"], 6), fmt(t["Gm"], 6), fmt(t["Bm"], 6),
          fmt(t["Tk"], 6), fmt(t["Rate_MVA"], 3), fmt(t["Up_Limit"], 2),
          t["Zero_Conn"], fmt(t["R0"], 6), fmt(t["X0"], 6),
          fmt(t["Gm0"], 6), fmt(t["Bm0"], 6)]
         for t in res["t2w"]],
    )

    # 4. generat_big.csv & generat_small.csv
    gen_headers = [
        "发电机名称", "数据组", "节点名", "节点类型", "单位",
        "P", "Q", "电压幅值", "电压相角", "Qmax", "Qmin", "Pmax", "Pmin",
        "有效", "同步机模型", "Xd'", "Xd''", "X2", "Tj", "额定容量MVA", "额定功率MW",
    ]
    for fname, rows in [("generat_big.csv", res["gens_big"]),
                        ("generat_small.csv", res["gens_small"])]:
        write_csv(
            csv_dir / fname,
            gen_headers,
            [[g["ID_Name"], g["GrpName"], g["Node_Name"], g["Mode_Ctrl"], g["Unit"],
              fmt(g["Pg"], 6), fmt(g["Qg"], 6), fmt(g["V0"], 6), fmt(g["Angle"], 6),
              fmt(g["Qmax"], 6), fmt(g["Qmin"], 6), fmt(g["Pmax"], 6), fmt(g["Pmin"], 6),
              g["Valid"], g["Gen_Model"],
              fmt(g["Xdp"], 6), fmt(g["Xdpp"], 6), fmt(g["X2"], 6), fmt(g["Tj"], 6),
              fmt(g["Rate_MVA"], 4), fmt(g["Rate_MW"], 4)]
             for g in rows],
        )

    # 5. load_big.csv & load_small.csv
    load_headers = [
        "负荷名称", "数据组", "负荷节点名", "单位标记",
        "P", "Q", "电压幅值", "电压相角", "有效标记",
    ]
    for fname, rows in [("load_big.csv", res["loads_big"]),
                        ("load_small.csv", res["loads_small"])]:
        write_csv(
            csv_dir / fname,
            load_headers,
            [[ld["ID_Name"], ld["GrpName"], ld["Node_Name"], ld["Unit"],
              fmt(ld["Pl"], 6), fmt(ld["Ql"], 6),
              fmt(ld["V0"], 6), fmt(ld["Angle"], 6), ld["Valid"]]
             for ld in rows],
        )


def write_batch_scripts(out_dir, psasp_data_path):
    is_exe = str(psasp_data_path).strip().lower().endswith(".exe")
    runner = '"%TOOL%"' if is_exe else 'python "%TOOL%"'
    big_bat = f"""@echo off
setlocal
if "%~1"=="" goto :usage
set DB=%~1
set FLAG=%~2
set TOOL={psasp_data_path}
set CSVDIR=%~dp0csv

echo === [1/5] 母线 bus ===
{runner} bus apply "%CSVDIR%\\bus.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [2/5] 交流线 acline ===
{runner} acline apply "%CSVDIR%\\acline.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [3/5] 变压器 t2w ===
{runner} t2w apply "%CSVDIR%\\t2w.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [4/5] 发电机 generat (大方式) ===
{runner} generat apply "%CSVDIR%\\generat_big.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [5/5] 负荷 load (大方式) ===
{runner} load apply "%CSVDIR%\\load_big.csv" --db "%DB%" %FLAG% || exit /b 1
endlocal
exit /b 0
:usage
echo 用法: %~nx0 ^<工程db目录^> [--yes]
echo 示例: %~nx0 "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db"
echo 写入: %~nx0 "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db" --yes
exit /b 1
"""
    small_bat = f"""@echo off
setlocal
if "%~1"=="" goto :usage
set DB=%~1
set FLAG=%~2
set TOOL={psasp_data_path}
set CSVDIR=%~dp0csv

echo === [1/2] 发电机 generat (小方式: 仅保留开机机组) ===
{runner} generat apply "%CSVDIR%\\generat_small.csv" --db "%DB%" %FLAG% || exit /b 1
echo === [2/2] 负荷 load (小方式: 日最小负荷) ===
{runner} load apply "%CSVDIR%\\load_small.csv" --db "%DB%" %FLAG% || exit /b 1
endlocal
exit /b 0
:usage
echo 用法: %~nx0 ^<工程db目录^> [--yes]
echo 示例: %~nx0 "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db"
echo 写入: %~nx0 "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db" --yes
exit /b 1
"""
    (out_dir / "apply_big_mode.bat").write_bytes(big_bat.replace("\r\n", "\n").replace("\n", "\r\n").encode("gbk"))
    (out_dir / "apply_small_mode.bat").write_bytes(small_bat.replace("\r\n", "\n").replace("\n", "\r\n").encode("gbk"))


def write_markdown_report(cfg, res, out_dir):
    cid = cfg["case_id"]
    lines = []
    lines.append(f"# {cfg['title']} — 参数自动计算总表\n")
    lines.append("## 1. 基准值选取\n")
    lines.append(f"- 基准容量 $S_B = {res['SB']:.1f}\\text{{ MVA}}$")
    lines.append(f"- 高压侧基准电压 $U_{{B1}} = {res['UB_HV']:.1f}\\text{{ kV}}$，基准阻抗 $Z_B = U_{{B1}}^2 / S_B = {res['ZB']:.2f}\\ \\Omega$，基准导纳 $Y_B = {res['YB']:.6e}\\text{{ S}}$")
    lines.append(f"- 低压侧（发电机机端）基准电压 $U_{{B2}} = {res['UB_LV']:.2f}\\text{{ kV}}$，系统频率 $f = {res['freq']:.0f}\\text{{ Hz}}$\n")

    lines.append("## 2. 220kV 交流线路单回标幺参数（双回建模为 2 条平行线）\n")
    lt = cfg["line_type"]
    lines.append(f"- 导线型号：`{lt['model']}`，长时允许载流量 `{lt['rate_kA']:.2f} kA`，上限 `{lt.get('up_limit_pct', 100.0):.0f}%`")
    lines.append(f"- $b_1 = 2\\pi f C_1 = {res['b1_s_km']:.6e}\\text{{ S/km}}$，$b_0 = 2\\pi f C_0 = {res['b0_s_km']:.6e}\\text{{ S/km}}$\n")
    lines.append("| 通道编号 | I侧母线 | J侧母线 | 长度(km) | R1* | X1* | B1/2* | R0* | X0* | B0/2* | 备注 |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for c in res["corridors"]:
        lines.append(
            f"| {c['prefix']}_1 / {c['prefix']}_2 | {c['i_bus']} | {c['j_bus']} | {c['length_km']:.1f} "
            f"| {c['R1']:.6f} | {c['X1']:.6f} | {c['B1_Half']:.6f} "
            f"| {c['R0']:.6f} | {c['X0']:.6f} | {c['B0_Half']:.6f} | {c['fault_mark']} |"
        )
    lines.append("")

    lines.append("## 3. 升压变压器参数（双绕组，D/YG，零序 JG）\n")
    lines.append("> **PSASP 7.4 变比方向说明（实测验证）**：PSASP 7.4 双绕组变压器非标准变比 `Tk = (U_J_tap/U_BJ) / (U_I_tap/U_BI)`（`Tk > 1` 时抬高 J 侧电压）。当 `I侧=机端低压侧(D)`、`J侧=220kV高压侧(YG)` 时，`Tk` 直接等于高压侧运行抽头标幺值 $k_{HV}^* = U_{HV,\\text{tap}} / U_{B1}$（如 `-5%` 抽头为 `0.999565`，`+5%` 抽头为 `1.104783`）。\n")
    lines.append("| 名称 | I侧(D) | J侧(YG) | 容量(MVA) | Vs% | 运行抽头 | 高压侧电压(kV) | 高压侧变比 $k_{HV}^*$ | PSASP `Tk` | X1* (=X0*) | 零序 |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
    for t in res["t2w"]:
        lines.append(
            f"| {t['ID_Name']} | {t['I_Name']} | {t['J_Name']} | {t['Rate_MVA']:.1f} | "
            f"{(t['X1']*t['Rate_MVA']/res['SB']*100):.2f}% | {t['tap_pct']:+.1f}% | {t['U_hv_tap_kV']:.2f} | "
            f"{t['Tk_hv_ratio']:.6f} | **{t['Tk']:.6f}** | {t['X1']:.6f} | {t['Zero_Conn']} |"
        )
    lines.append("")

    lines.append("> **工程假设说明**：变压器零序阻抗若题目未单列，按常规工程假设取 `X0 = X1, R0 = 0`（三相短路不受影响，接地故障受影响）；发电机 `Rate_MVA = 100` 为系统基准归算值（与已归算至 `SB=100MVA` 的 `Xd'/Xd''/X2/Tj` 自洽）。\n")
    lines.append("## 4. 发电机参数（已归算至 $S_B=100\\text{ MVA}$，PSASP 同步机模型 0，`Sn=100`）\n")
    gen_cfg = cfg["generators"]
    lines.append(f"- 功率裕度：`{gen_cfg['reserve_ratio']*100:.1f}%`，厂用电率：`{gen_cfg['aux_power_ratio']*100:.1f}%`\n")
    lines.append("| 机组 | 母线 | 节点类型 | 额定 $S_N$(MVA) | 发电毛出力(MW) | 上网净出力(MW) | `Pg`(p.u.) | `Pmax/Pmin`(p.u.) | `Xd'`(100) | `Xd''`(100) | `X2`(100) | `Tj`(100) | 大/小方式 |")
    lines.append("|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---|")
    for gb, gs in zip(res["gens_big"], res["gens_small"]):
        st = f"大:{'开' if gb['Valid'] else '停'} / 小:{'开' if gs['Valid'] else '停'}"
        lines.append(
            f"| {gb['ID_Name']} | {gb['Node_Name']} | {gb['Mode_Ctrl']} | {gb['S_rated_MVA']:.2f} | "
            f"{gb['P_gross_MW']:.2f} | {gb['P_net_MW']:.2f} | **{gb['Pg']:.6f}** | "
            f"{gb['Pmax']:.2f}/{gb['Pmin']:.2f} | {gb['Xdp']:.6f} | {gb['Xdpp']:.6f} | "
            f"{gb['X2']:.6f} | {gb['Tj']:.6f} | {st} |"
        )
    lines.append(f"\n- 大方式电厂总上网有功：**{res['total_gen_big']:.2f} MW**；小方式电厂总上网有功：**{res['total_gen_small']:.2f} MW**\n")

    lines.append("## 5. 大方式 / 小方式负荷参数\n")
    lines.append(f"- 日最小负荷系数：`{cfg['loads']['min_load_factor']}`\n")
    lines.append("| 负荷名 | 母线 | 大方式 P+jQ (MVA) | 大方式 `Pl / Ql` (p.u.) | 小方式 P+jQ (MVA) | 小方式 `Pl / Ql` (p.u.) |")
    lines.append("|---|---|---|---|---|---|")
    for lb, ls in zip(res["loads_big"], res["loads_small"]):
        lines.append(
            f"| {lb['ID_Name']} | {lb['Node_Name']} | {lb['P_MW']:.2f} + j{lb['Q_Mvar']:.2f} | "
            f"`{lb['Pl']:.6f}` / `{lb['Ql']:.6f}` | {ls['P_MW']:.2f} + j{ls['Q_Mvar']:.2f} | "
            f"`{ls['Pl']:.6f}` / `{ls['Ql']:.6f}` |"
        )
    sb_p, sb_q = res["sum_load_big"]
    ss_p, ss_q = res["sum_load_small"]
    lines.append(
        f"| **全网合计** | — | **{sb_p:.2f} + j{sb_q:.2f}** | "
        f"`{sb_p/res['SB']:.4f}` / `{sb_q/res['SB']:.4f}` | **{ss_p:.2f} + j{ss_q:.2f}** | "
        f"`{ss_p/res['SB']:.4f}` / `{ss_q/res['SB']:.4f}` |\n"
    )

    if "transient_fault" in cfg:
        tf = cfg["transient_fault"]
        lines.append("## 6. 暂态稳定故障设置核对\n")
        lines.append(f"- 仿真总时长：`{tf['duration_s']} s`")
        lines.append(f"- 故障线路与位置：`{tf['line']}`，距 I 侧 `{tf['location_pct']}%`")
        for ev in tf["sequence"]:
            lines.append(f"  - `t = {ev['t_s']} s`：{ev['event']}")
        lines.append("")

    md_path = out_dir / f"{cid}_参数计算总表.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path


def draw_blueprint(cfg, res, out_dir):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    fig, ax = plt.subplots(figsize=(14, 8), dpi=180)
    ax.set_xlim(0.0, 1.0)
    ax.set_ylim(0.0, 1.0)
    ax.axis("off")

    bus_pos = {b["Bus_Name"]: b["pos"] for b in res["buses"]}

    # Title banner
    ax.text(
        0.50, 0.955,
        f"{cfg['title']} — PSASP 7.4 空骨架建模与元件命名蓝图",
        ha="center", va="center", fontsize=15, fontweight="bold", color="#1B365D",
    )
    ax.text(
        0.50, 0.915,
        f"SB={res['SB']:.0f}MVA | UB={res['UB_HV']:.0f}kV/{res['UB_LV']:.1f}kV | 仅需按图中名称连线，数值全部由 CSV 一键注入",
        ha="center", va="center", fontsize=10, color="#4A5568",
    )

    # Draw double-circuit corridors
    for c in res["corridors"]:
        x1, y1 = bus_pos[c["i_bus"]]
        x2, y2 = bus_pos[c["j_bus"]]
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / dist * 0.008, dx / dist * 0.008
        for sgn in (-1, 1):
            ax.plot([x1 + sgn * nx, x2 + sgn * nx],
                    [y1 + sgn * ny, y2 + sgn * ny],
                    color="#2B6CB0", lw=2.0, zorder=1)
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        # Direction arrow at midpoint
        ax.annotate(
            "", xy=(mx + dx * 0.06, my + dy * 0.06), xytext=(mx - dx * 0.06, my - dy * 0.06),
            arrowprops=dict(arrowstyle="->", color="#1A365D", lw=1.6), zorder=3,
        )
        lbl = f"{c['prefix']}_1 / {c['prefix']}_2\n{c['length_km']:.0f} km"
        off_y = 0.042 if abs(dy) < 0.1 else 0.0
        off_x = 0.055 if abs(dx) < 0.1 else 0.0
        ax.text(
            mx + off_x, my + off_y, lbl,
            ha="center", va="center", fontsize=8.8, fontweight="bold", color="#1A365D",
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#EDF2F7", edgecolor="#CBD5E0", lw=0.8),
            zorder=4,
        )
        if c.get("fault_mark"):
            pct = 0.40
            tf_cfg = cfg.get("transient_fault") or {}
            if tf_cfg.get("line", "").startswith(c["prefix"]) and "location_pct" in tf_cfg:
                pct = float(tf_cfg["location_pct"]) / 100.0
            fx = x1 + pct * dx
            fy = y1 + pct * dy
            ax.scatter([fx], [fy], color="#E53E3E", s=90, marker="X", zorder=6)
            ax.text(
                fx, fy - 0.055, f"★ {c['fault_mark']}",
                ha="center", va="top", fontsize=8.5, fontweight="bold", color="#C53030",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="#FFF5F5", edgecolor="#FC8181", lw=0.9),
                zorder=6,
            )

    # Draw transformers
    for t in res["t2w"]:
        x1, y1 = bus_pos[t["I_Name"]]
        x2, y2 = bus_pos[t["J_Name"]]
        ax.plot([x1, x2], [y1, y2], color="#D69E2E", lw=2.4, zorder=1)
        mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        ax.text(
            mx, my + 0.022,
            f"{t['ID_Name']} (D/YG, Tk={t['Tk']:.4f})",
            ha="center", va="bottom", fontsize=8.0, fontweight="bold", color="#975A16",
            bbox=dict(boxstyle="round,pad=0.15", facecolor="#FEFCBF", edgecolor="#ECC94B", lw=0.7),
            zorder=4,
        )

    # Draw buses
    for b in res["buses"]:
        x, y = b["pos"]
        is_hv = b["level"] == "HV"
        fc = "#2B6CB0" if is_hv else "#2F855A"
        w, h = (0.095, 0.058) if is_hv else (0.085, 0.050)
        box = FancyBboxPatch(
            (x - w / 2, y - h / 2), w, h,
            boxstyle="round,pad=0.008", facecolor=fc, edgecolor="#1A202C", lw=1.3, zorder=5,
        )
        ax.add_patch(box)
        ax.text(
            x, y + 0.007, b["Bus_Name"],
            ha="center", va="center", fontsize=10, fontweight="bold", color="white", zorder=6,
        )
        ax.text(
            x, y - 0.015, f"{b['station']} ({b['Base_kV']:.1f}kV)",
            ha="center", va="center", fontsize=7.5, color="#EBF8FF", zorder=6,
        )

    # Annotate Loads
    for lb, ls in zip(res["loads_big"], res["loads_small"]):
        x, y = bus_pos[lb["Node_Name"]]
        dy = 0.068 if y > 0.5 else -0.068
        ax.text(
            x, y + dy,
            f"{lb['ID_Name']}\n大:{lb['P_MW']:.0f}+j{lb['Q_Mvar']:.0f} | 小:{ls['P_MW']:.1f}+j{ls['Q_Mvar']:.1f}",
            ha="center", va="center", fontsize=7.8, color="#2D3748",
            bbox=dict(boxstyle="round,pad=0.2", facecolor="#F7FAFC", edgecolor="#A0AEC0", lw=0.8),
            zorder=5,
        )

    # Annotate Generators
    for gb, gs in zip(res["gens_big"], res["gens_small"]):
        x, y = bus_pos[gb["Node_Name"]]
        if gb["Mode_Ctrl"] == "Slack":
            ax.text(
                x, y - 0.085,
                f"{gb['ID_Name']} (Slack)\nV=1.0, Xd'={gb['Xdp']}, Tj={gb['Tj']}s",
                ha="center", va="center", fontsize=8.0, color="#742A2A",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="#FFF5F5", edgecolor="#FEB2B2", lw=0.9),
                zorder=5,
            )
        else:
            sm_txt = "开" if gs["Valid"] else "停"
            ax.text(
                x, y - 0.048,
                f"{gb['ID_Name']} (PV, Pg={gb['Pg']:.3f}, 小:{sm_txt})",
                ha="center", va="top", fontsize=7.6, color="#22543D",
                bbox=dict(boxstyle="round,pad=0.16", facecolor="#F0FFF4", edgecolor="#9AE6B4", lw=0.8),
                zorder=5,
            )

    out_png = out_dir / f"{cfg['case_id']}_PSASP建模参考图.png"
    fig.savefig(out_png, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return out_png


def export_menu_jsons(cfg, res, out_dir):
    """导出兼容 psasp-menu.exe【导入 JSON 改数值】的扁平改值表（大方式 / 小方式）。"""
    json_dir = out_dir / "json"
    json_dir.mkdir(parents=True, exist_ok=True)
    cid = cfg["case_id"]

    big = {}
    # 1. 母线 bus（无数据组，直接以 Bus_Name 为键）
    for b in res["buses"]:
        big[b["Bus_Name"]] = {
            "Zone_No": int(b["Zone_No"]),
            "Base_kV": round(b["Base_kV"], 4),
            "Vmax_kV": round(b["Vmax_kV"], 4),
            "Vmin_kV": round(b["Vmin_kV"], 4),
            "BusType": int(b["BusType"]),
        }
    # 2. 交流线 acline
    for l in res["lines"]:
        big[l["ID_Name"]] = {
            "Unit": int(l["Unit"]),
            "R1": round(l["R1"], 6),
            "X1": round(l["X1"], 6),
            "B1_Half": round(l["B1_Half"], 6),
            "R0": round(l["R0"], 6),
            "X0": round(l["X0"], 6),
            "B0_Half": round(l["B0_Half"], 6),
            "Rate_Ka": round(l["Rate_Ka"], 5),
            "Up_Limit": round(l["Up_Limit"], 2),
            "Length_Km": round(l["Length_Km"], 3),
            "Valid": int(l["Valid"]),
        }
    # 3. 变压器 t2w
    for t in res["t2w"]:
        big[t["ID_Name"]] = {
            "Valid": int(t["Valid"]),
            "I_Conn": t["I_Conn"],
            "J_Conn": t["J_Conn"],
            "Unit": int(t["Unit"]),
            "R1": round(t["R1"], 6),
            "X1": round(t["X1"], 6),
            "Gm": round(t["Gm"], 6),
            "Bm": round(t["Bm"], 6),
            "Tk": round(t["Tk"], 6),
            "Rate_MVA": round(t["Rate_MVA"], 3),
            "Up_Limit": round(t["Up_Limit"], 2),
            "Zero_Conn": t["Zero_Conn"],
            "R0": round(t["R0"], 6),
            "X0": round(t["X0"], 6),
            "Gm0": round(t["Gm0"], 6),
            "Bm0": round(t["Bm0"], 6),
        }

    def _gen_dict(g):
        return {
            "Valid": int(g["Valid"]),
            "Mode_Ctrl": g["Mode_Ctrl"],
            "Unit": int(g["Unit"]),
            "Pg": round(g["Pg"], 6),
            "Qg": round(g["Qg"], 6),
            "V0": round(g["V0"], 6),
            "Angle": round(g["Angle"], 6),
            "Qmax": round(g["Qmax"], 6),
            "Qmin": round(g["Qmin"], 6),
            "Pmax": round(g["Pmax"], 6),
            "Pmin": round(g["Pmin"], 6),
            "Gen_Model": int(g["Gen_Model"]),
            "Xdp": round(g["Xdp"], 6),
            "Xdpp": round(g["Xdpp"], 6),
            "X2": round(g["X2"], 6),
            "Tj": round(g["Tj"], 6),
            "Rate_MVA": round(g["Rate_MVA"], 4),
            "Rate_MW": round(g["Rate_MW"], 4),
        }

    def _load_dict(ld):
        return {
            "Unit": int(ld["Unit"]),
            "Pl": round(ld["Pl"], 6),
            "Ql": round(ld["Ql"], 6),
            "V0": round(ld["V0"], 6),
            "Angle": round(ld["Angle"], 6),
            "Valid": int(ld["Valid"]),
        }

    # 4 & 5. 发电机 + 负荷（大方式）
    for g in res["gens_big"]:
        big[g["ID_Name"]] = _gen_dict(g)
    for ld in res["loads_big"]:
        big[ld["ID_Name"]] = _load_dict(ld)

    # 小方式（仅需更新发电机开停机与日最小负荷）
    small = {}
    for g in res["gens_small"]:
        small[g["ID_Name"]] = _gen_dict(g)
    for ld in res["loads_small"]:
        small[ld["ID_Name"]] = _load_dict(ld)

    p_big = json_dir / f"{cid}_大方式_改值.json"
    p_small = json_dir / f"{cid}_小方式_改值.json"
    p_big.write_text(json.dumps(big, ensure_ascii=False, indent=2), encoding="utf-8")
    p_small.write_text(json.dumps(small, ensure_ascii=False, indent=2), encoding="utf-8")
    return p_big, p_small


def main():
    ap = argparse.ArgumentParser(description="PSASP 7.4 通用参数计算与 CSV/JSON 导出工具")
    ap.add_argument("config", help="题目 JSON 配置文件路径，如 cases/case_B1.json")
    ap.add_argument("--out", help="输出目录（默认 output/<case_id>）")
    ap.add_argument("--psasp-data", default=DEFAULT_PSASP_DATA,
                    help="psasp_data.py 路径（用于生成一键注入 bat）")
    ap.add_argument("--no-plot", action="store_true", help="跳过绘制建模参考图")
    args = ap.parse_args()

    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    out_dir = Path(args.out) if args.out else (Path(__file__).resolve().parent / "output" / cfg["case_id"])
    out_dir.mkdir(parents=True, exist_ok=True)

    res = compute_all(cfg)
    export_csvs(res, out_dir)
    p_big, p_small = export_menu_jsons(cfg, res, out_dir)
    write_batch_scripts(out_dir, args.psasp_data)
    md_path = write_markdown_report(cfg, res, out_dir)
    png_path = None
    if not args.no_plot:
        try:
            png_path = draw_blueprint(cfg, res, out_dir)
        except ImportError:
            print("[i] 未安装 matplotlib，跳过绘制建模参考图（其余参数表/CSV/JSON 均已生成）。")

    print(f"[OK] {cfg['case_id']} 计算与导出完成 -> {out_dir}")
    print(f"  - 参数总表: {md_path}")
    print(f"  - CSV 目录: {out_dir / 'csv'} (7 份 兼容表)")
    print(f"  - 改值JSON: {p_big.name} / {p_small.name} (供 psasp-menu.exe 直接导入)")
    print(f"  - 批处理  : apply_big_mode.bat / apply_small_mode.bat")
    if png_path:
        print(f"  - 建模蓝图: {png_path}")


if __name__ == "__main__":
    main()
