#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从课程设计题目 Word (.docx) 半自动提取全部参数 -> 生成 case_<题号>.json 并自动算参
====================================================================================

原理:
  1. 自动解析 Word 中的全部文字和表格（负荷、机组、主变、线路单位参数、平衡机、暂态故障等，占 90% 参数）
  2. 自动提取 Word 里嵌入的拓扑图并弹窗打开
  3. 终端里只需看图输入 6 条双回线路的起止站和长度（例如: 1 2 20），30 秒搞定
  4. 自动生成 cases/case_<题号>.json，并自动调用 psasp_calc.py 产出全套 CSV 与参数总表

用法:
  交互式（推荐，也可直接把 .docx 拖到「从Word生成JSON.bat」上）:
      python docx_to_json.py 电力系统分析课程设计B1-运行方式分析和计算.docx

  命令行无交互模式（脚本/自动化测试用）:
      python docx_to_json.py 题目.docx --lines "1-2:20,1-3:20,2-4:10,4-5:12,5-6:24,3-6:24"
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

try:
    import docx
except ImportError:
    docx = None


def _norm_sign(s):
    return s.replace("＋", "+").replace("－", "-").replace("—", "-").replace(" ", "")


def _float_match(pattern, text, default=None, flags=re.S, defaults_log=None, field_label=None):
    m = re.search(pattern, text, flags)
    if not m:
        if defaults_log is not None and field_label:
            defaults_log.append(f"{field_label}={default}")
        return default
    return float(_norm_sign(m.group(1)))


def extract_first_image(docx_path):
    """提取 Word 内第一张图片（通常是网络拓扑图）到临时文件。"""
    with zipfile.ZipFile(docx_path, "r") as zf:
        imgs = sorted(
            [n for n in zf.namelist()
             if n.startswith("word/media/") and n.lower().endswith((".png", ".jpg", ".jpeg", ".bmp"))]
        )
        if not imgs:
            return None
        ext = Path(imgs[0]).suffix
        tmp = Path(tempfile.gettempdir()) / f"psasp_topo_preview{ext}"
        tmp.write_bytes(zf.read(imgs[0]))
        return tmp


def parse_docx(docx_path):
    if docx is None:
        raise ImportError("缺少 python-docx 库，请先运行: pip install python-docx")
    doc = docx.Document(docx_path)
    full_text = "\n".join(p.text.strip() for p in doc.paragraphs if p.text.strip())

    # 1. 题号与标题
    m_title = re.search(r"课程设计题目[：:]\s*([^\n]+)", full_text)
    raw_title = m_title.group(1).strip() if m_title else Path(docx_path).stem
    m_id = re.search(r"([A-Za-z]\d+)", raw_title) or re.search(r"([A-Za-z]\d+)", Path(docx_path).stem)
    case_id = m_id.group(1).upper() if m_id else "CUSTOM"

    defaults_used = []
    # 2. 基准电压
    ub_hv = _float_match(r"电压恒定在\s*([\d.]+)\s*kV", full_text, 230.0,
                         defaults_log=defaults_used, field_label="UB_HV_kV")

    # 3. 负荷表 (Table 0)
    loads_items = []
    if len(doc.tables) >= 1:
        for row in doc.tables[0].rows[1:]:
            cells = [c.text.strip() for c in row.cells]
            if len(cells) < 3:
                continue
            m_num = re.search(r"#?(\d+)", cells[0])
            m_pq = re.search(r"([\d.]+)\s*\+\s*[jJ]\s*([\d.]+)", cells[2])
            if m_num and m_pq:
                n = int(m_num.group(1))
                loads_items.append({
                    "name": f"LD{n}",
                    "bus": f"Bus{n}",
                    "P_max_MW": float(m_pq.group(1)),
                    "Q_max_Mvar": float(m_pq.group(2)),
                })

    daily_lf = _float_match(r"日负荷率[：:]\s*([\d.]+)", full_text, 0.84,
                            defaults_log=defaults_used, field_label="日负荷率")
    min_lf = _float_match(r"日最小负荷系数[：:]\s*([\d.]+)", full_text, 0.62,
                          defaults_log=defaults_used, field_label="日最小负荷系数")

    # 4. 线路单位参数
    m_model = re.search(r"型号均为\s*([A-Za-z0-9×*xX\-]+)", full_text)
    line_model = m_model.group(1).replace("*", "×") if m_model else "LGJ-2×300"

    r1 = _float_match(r"正序参数[^;\n]*?r\s*=\s*([\d.]+)", full_text, 0.054,
                      defaults_log=defaults_used, field_label="r1")
    x1 = _float_match(r"正序参数[^;\n]*?x\s*=\s*([\d.]+)", full_text, 0.308,
                      defaults_log=defaults_used, field_label="x1")
    c1 = _float_match(r"正序参数[^;\n]*?C\s*=\s*([\d.]+)", full_text, 0.0116,
                      defaults_log=defaults_used, field_label="C1")
    r0 = _float_match(r"零序参数[^;\n]*?r0\s*=\s*([\d.]+)", full_text, 0.204,
                      defaults_log=defaults_used, field_label="r0")
    x0 = _float_match(r"零序参数[^;\n]*?x0\s*=\s*([\d.]+)", full_text, 0.968,
                      defaults_log=defaults_used, field_label="x0")
    c0 = _float_match(r"零序参数[^;\n]*?C0\s*=\s*([\d.]+)", full_text, 0.0078,
                      defaults_log=defaults_used, field_label="C0")
    rate_a = _float_match(r"最大电流[：:]\s*([\d.]+)\s*A", full_text, 1190.0,
                          defaults_log=defaults_used, field_label="最大电流A")

    # 5. 发电机表 (Table 1)
    units = []
    t_capacities = []
    ub_lv = 13.8
    if len(doc.tables) >= 2:
        g_idx = 1
        for row in doc.tables[1].rows[1:]:
            cells = [c.text.strip() for c in row.cells]
            if len(cells) < 14 or not re.search(r"\d", cells[0]):
                continue
            cnt = int(float(cells[0]))
            p_rated = float(cells[1])
            v_rated = float(cells[2])
            ub_lv = v_rated
            cosphi = float(cells[3])
            s_tr = float(cells[4])
            xd, xdp, xdpp = float(cells[5]), float(cells[6]), float(cells[7])
            xq, x2, td0p, tj = float(cells[8]), float(cells[9]), float(cells[10]), float(cells[11])
            pmax, pmin = float(cells[12]), float(cells[13])
            for _ in range(cnt):
                units.append({
                    "name": f"G{g_idx}",
                    "bus": f"Bus{6 + g_idx}",
                    "P_rated_MW": p_rated,
                    "cos_phi": cosphi,
                    "V_rated_kV": v_rated,
                    "V0_pu": 1.0,
                    "Pmax_MW": pmax,
                    "Pmin_MW": pmin,
                    "Xd": xd, "Xdp": xdp, "Xdpp": xdpp,
                    "Xq": xq, "X2": x2, "Td0p_s": td0p, "Tj_s": tj,
                    "online_big": True,
                    "online_small": False,
                })
                t_capacities.append(s_tr)
                g_idx += 1

    # 判断轻载（小方式）开哪一台机组
    m_light = re.search(r"轻载方式[：:][^\n]+", full_text)
    light_line = m_light.group(0) if m_light else ""
    m_light_mw = re.search(r"(\d+(?:\.\d+)?)\s*MW", light_line)
    if units:
        picked = False
        if m_light_mw:
            target_mw = float(m_light_mw.group(1))
            for u in units:
                if abs(u["P_rated_MW"] - target_mw) < 1e-3:
                    u["online_small"] = True
                    picked = True
                    break
        if not picked:
            units[0]["online_small"] = True

    reserve_pct = _float_match(r"保留\s*([\d.]+)%\s*的?功率裕度", full_text, 10.0,
                               defaults_log=defaults_used, field_label="功率裕度%")
    aux_pct = _float_match(r"厂用电[^%\n]*?([\d.]+)%", full_text, 8.0,
                           defaults_log=defaults_used, field_label="厂用电%")

    # 6. 升压变参数
    vs_matches = [float(v) for v in re.findall(r"Vs%\s*=\s*([\d.]+)%", full_text)]
    if not vs_matches:
        vs_matches = [11.0]
        defaults_used.append("Vs%=11.0")
    u_hv_nom = _float_match(r"变比\s*[\d.]+\s*kV\s*/\s*([\d.]+)\s*kV", full_text, 242.0,
                            defaults_log=defaults_used, field_label="主变高压额定kV")
    tap_pct = _float_match(r"运行在\s*([+\-＋－]?\s*[\d.]+)%", full_text, 0.0,
                           defaults_log=defaults_used, field_label="主变抽头%")

    transformers = []
    for i, u in enumerate(units):
        vs = vs_matches[i] if i < len(vs_matches) else vs_matches[-1]
        transformers.append({
            "name": f"T{i + 1}",
            "i_bus": u["bus"],
            "j_bus": "Bus6",
            "i_conn": "D",
            "j_conn": "YG",
            "zero_conn": "JG",
            "S_rated_MVA": t_capacities[i],
            "Vs_pct": vs,
            "U_LV_kV": u["V_rated_kV"],
            "U_HV_nom_kV": u_hv_nom,
            "tap_pct": tap_pct,
            "up_limit_pct": 100.0,
        })

    # 7. 平衡节点参数
    m_sl = re.search(r"平衡节点参数[：:][^\n]+", full_text)
    sl_line = m_sl.group(0) if m_sl else ""
    sl_v = _float_match(r"V\s*=\s*([\d.]+)", sl_line, 1.0)
    sl_xdp = _float_match(r"Xd[`'’′]\s*=\s*([\d.]+)", sl_line, 0.0001)
    sl_xdpp = _float_match(r"Xd(?:``|''|’’|″|\")\s*=\s*([\d.]+)", sl_line, sl_xdp)
    sl_x2 = _float_match(r"X2\s*=\s*([\d.]+)", sl_line, sl_xdp)
    sl_tj = _float_match(r"TJ\s*=\s*([\d.]+)", sl_line, 1000.0)

    # 8. 暂态故障描述（同时兼容「仿真时长 10s」与「仿真时间取 15s」）
    tf_dur = _float_match(r"仿真(?:时长|时间)[^\d\n]{0,6}([\d.]+)\s*s", full_text, 10.0,
                          defaults_log=defaults_used, field_label="暂态仿真时长s")
    m_tf_line = re.search(r"[（(]1[)）][^\n]+", full_text)
    tf_desc = m_tf_line.group(0).strip() if m_tf_line else ""
    m_fault_bus = re.search(r"(?:节点|#)(\d+)[^%\n]*?发电厂G[^%\n]*?([\d.]+)%", tf_desc)
    fault_i_bus = f"Bus{m_fault_bus.group(1)}" if m_fault_bus else None
    fault_pct = float(m_fault_bus.group(2)) if m_fault_bus else None

    # 9. 母线列表（默认布局坐标）
    default_pos = {
        "Bus1": [0.10, 0.52],
        "Bus2": [0.32, 0.78],
        "Bus3": [0.46, 0.24],
        "Bus4": [0.56, 0.78],
        "Bus5": [0.76, 0.78],
        "Bus6": [0.76, 0.32],
    }
    buses = [
        {"name": "Bus1", "station": "#1(500kV/无穷大)", "level": "HV", "pos": default_pos["Bus1"]},
        {"name": "Bus2", "station": "#2", "level": "HV", "pos": default_pos["Bus2"]},
        {"name": "Bus3", "station": "#3", "level": "HV", "pos": default_pos["Bus3"]},
        {"name": "Bus4", "station": "#4", "level": "HV", "pos": default_pos["Bus4"]},
        {"name": "Bus5", "station": "#5", "level": "HV", "pos": default_pos["Bus5"]},
        {"name": "Bus6", "station": "G电厂220kV", "level": "HV", "pos": default_pos["Bus6"]},
    ]
    n_u = len(units)
    for i, u in enumerate(units):
        y = 0.46 - i * (0.28 / max(1, n_u - 1)) if n_u > 1 else 0.32
        buses.append({
            "name": u["bus"],
            "station": f"{u['name']}机端",
            "level": "LV",
            "pos": [0.92, round(y, 2)],
        })

    cfg = {
        "case_id": case_id,
        "title": raw_title,
        "base": {
            "SB_MVA": 100.0,
            "UB_HV_kV": ub_hv,
            "UB_LV_kV": ub_lv,
            "freq_Hz": 50.0,
        },
        "buses": buses,
        "line_type": {
            "model": line_model,
            "r1_ohm_per_km": r1,
            "x1_ohm_per_km": x1,
            "c1_uF_per_km": c1,
            "r0_ohm_per_km": r0,
            "x0_ohm_per_km": x0,
            "c0_uF_per_km": c0,
            "rate_kA": round(rate_a / 1000.0, 5),
            "up_limit_pct": 100.0,
        },
        "corridors": [],
        "loads": {
            "min_load_factor": min_lf,
            "daily_load_factor": daily_lf,
            "items": loads_items,
        },
        "slack": {
            "name": "G0",
            "bus": "Bus1",
            "V0_pu": sl_v,
            "Angle_deg": 0.0,
            "Xdp_pu": sl_xdp,
            "Xdpp_pu": sl_xdpp,
            "X2_pu": sl_x2,
            "Tj_s": sl_tj,
        },
        "generators": {
            "reserve_ratio": round(reserve_pct / 100.0, 6),
            "aux_power_ratio": round(aux_pct / 100.0, 6),
            "units": units,
        },
        "transformers": transformers,
        "transient_fault": {
            "duration_s": tf_dur,
            "line": f"L{m_fault_bus.group(1)}6_1 ({fault_i_bus} -> Bus6)" if m_fault_bus else "待核对",
            "location_pct": fault_pct if fault_pct is not None else 0.0,
            "sequence": [{"t_s": 0.0, "event": tf_desc}] if tf_desc else [],
        },
    }
    if defaults_used:
        cfg["_defaults"] = defaults_used
    return cfg, fault_i_bus, fault_pct


def _norm_node(tok):
    t = tok.strip().upper().lstrip("#")
    if t in ("G", "BUS6", "6"):
        return 6
    m = re.search(r"(\d+)", t)
    if not m:
        raise ValueError(f"无法识别节点名: {tok}")
    return int(m.group(1))


def make_corridor(i_num, j_num, length_km, fault_i_bus=None, fault_pct=None):
    # 统一规范为小号在前（I小 -> J大），确保与 psasp-menu.exe 智能重命名 L<小><大>_1/_2 完全一致
    if i_num > j_num:
        i_num, j_num = j_num, i_num
    i_bus, j_bus = f"Bus{i_num}", f"Bus{j_num}"
    cor = {
        "prefix": f"L{i_num}{j_num}",
        "i_bus": i_bus,
        "j_bus": j_bus,
        "length_km": float(length_km),
        "circuits": 2,
    }
    if fault_i_bus and i_bus == fault_i_bus and j_bus == "Bus6" and fault_pct is not None:
        cor["fault_mark"] = f"{fault_pct:g}% 故障点"
    return cor


def parse_lines_arg(lines_str, fault_i_bus, fault_pct):
    cors = []
    for item in lines_str.split(","):
        item = item.strip()
        if not item:
            continue
        m = re.match(r"([#A-Za-z0-9]+)\s*[-–—]\s*([#A-Za-z0-9]+)\s*[:=\s]\s*([\d.]+)", item)
        if not m:
            raise ValueError(f"线路格式不对: '{item}'，应如 '1-2:20'")
        cors.append(make_corridor(_norm_node(m.group(1)), _norm_node(m.group(2)), m.group(3), fault_i_bus, fault_pct))
    return cors


def prompt_corridors(fault_i_bus, fault_pct):
    print("\n" + "=" * 62)
    print("请对照弹出的拓扑图，输入双回线路的「起点 终点 长度(km)」")
    print("  · 电厂 G 可以直接输入 G 或 6")
    print("  · 支持一行全输完（逗号隔开），虚构示例（请按自己题目拓扑图填写）:")
    print("      1 2 15，1 3 18，2 4 14，4 5 16，5 G 22，3 G 25")
    print("  · 也支持一行输一条；全部输完后直接按回车结束")
    if fault_i_bus:
        print(f"  · 提示: 暂态故障在 {fault_i_bus} -> Bus6 方向，该线路请把 {fault_i_bus.replace('Bus','')} 写在前面")
    print("=" * 62)
    cors = []
    while True:
        try:
            raw = input(f"  请输入线路（当前已有 {len(cors)} 条，直接回车结束）> ").strip()
        except EOFError:
            break
        if not raw:
            if cors:
                break
            print("  [!] 至少需要输入 1 条线路。")
            continue
        # 支持中文/英文逗号或分号分隔多条线路
        chunks = [ch.strip() for ch in re.split(r"[,，;；]+", raw) if ch.strip()]
        for ch in chunks:
            parts = [p for p in re.split(r"[\s\-–—:]+", ch) if p]
            if len(parts) < 3:
                print(f"  [!] 跳过格式不对的项: '{ch}'（应如 '1 2 20' 或 '5 G 24'）")
                continue
            try:
                i_n = _norm_node(parts[0])
                j_n = _norm_node(parts[1])
                length = float(parts[2])
            except ValueError as e:
                print(f"  [!] 跳过 '{ch}': {e}")
                continue
            c = make_corridor(i_n, j_n, length, fault_i_bus, fault_pct)
            cors.append(c)
            print(f"      + [{len(cors)}] {c['prefix']}_1 / {c['prefix']}_2 ({c['i_bus']} -> {c['j_bus']}, {c['length_km']} km)")
    return cors


def main():
    ap = argparse.ArgumentParser(description="从课程设计题目 Word (.docx) 自动提取参数并生成 JSON")
    ap.add_argument("docx", help="题目 .docx 文件路径")
    ap.add_argument("--lines", help="非交互输入线路，如 '1-2:20,1-3:20,2-4:10,4-5:12,5-6:24,3-6:24'")
    ap.add_argument("--out-json", help="输出 JSON 路径（默认 cases/case_<题号>.json）")
    ap.add_argument("--no-open", action="store_true", help="不自动弹窗打开拓扑图")
    ap.add_argument("--no-calc", action="store_true", help="仅生成 JSON，不自动运行 psasp_calc.py")
    args = ap.parse_args()

    docx_path = Path(args.docx).resolve()
    if not docx_path.exists():
        print(f"[x] 找不到文件: {docx_path}", file=sys.stderr)
        sys.exit(1)

    cfg, fault_i_bus, fault_pct = parse_docx(docx_path)

    print(f"[OK] 已从 Word 自动提取 90% 参数（题号: {cfg['case_id']}）:")
    print(f"  · 基准电压 : {cfg['base']['UB_HV_kV']} kV / {cfg['base']['UB_LV_kV']} kV")
    print(f"  · 负荷站点 : {len(cfg['loads']['items'])} 个（最小负荷系数 {cfg['loads']['min_load_factor']}）")
    print(f"  · 发电机组 : {len(cfg['generators']['units'])} 台（裕度 {cfg['generators']['reserve_ratio']*100:.0f}%, 厂用电 {cfg['generators']['aux_power_ratio']*100:.0f}%）")
    t0 = cfg["transformers"][0] if cfg["transformers"] else {}
    print(f"  · 升压主变 : {len(cfg['transformers'])} 台（Vs%={t0.get('Vs_pct')}%, 抽头 {t0.get('tap_pct',0):+.1f}%）")
    print(f"  · 平衡节点 : Xd'={cfg['slack']['Xdp_pu']}, Tj={cfg['slack']['Tj_s']} s")

    if cfg.get("_defaults"):
        print(f"  [!] 注意：以下字段在 Word 中未匹配到，已使用默认值（请务必核对 JSON）：")
        print("      " + "，".join(cfg["_defaults"]))

    if args.lines:
        cfg["corridors"] = parse_lines_arg(args.lines, fault_i_bus, fault_pct)
    else:
        if not args.no_open:
            img = extract_first_image(docx_path)
            if img and sys.platform == "win32":
                print(f"[*] 正在打开 Word 中的拓扑图供对照: {img}")
                os.startfile(str(img))
        cfg["corridors"] = prompt_corridors(fault_i_bus, fault_pct)

    script_dir = Path(__file__).resolve().parent
    out_json = Path(args.out_json) if args.out_json else (script_dir / "cases" / f"case_{cfg['case_id']}.json")
    out_json.parent.mkdir(parents=True, exist_ok=True)
    if out_json.exists() and not args.lines:
        ans = input(f"[!] {out_json.name} 已存在，确认覆盖？[Y/n]: ").strip().lower()
        if ans in ("n", "no"):
            print("已取消写入。")
            return
    out_json.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[OK] 已生成题目配置: {out_json}")

    if not args.no_calc:
        calc_py = script_dir / "psasp_calc.py"
        if calc_py.exists():
            print("[*] 自动调用 psasp_calc.py 计算全套标幺值与 CSV ...")
            subprocess.run([sys.executable, str(calc_py), str(out_json)], check=True)


if __name__ == "__main__":
    main()
