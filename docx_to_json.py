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
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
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


def _unfilter_scanline(ftype, line, prev, bpp):
    """就地还原 PNG 的 5 种行过滤（0=None/1=Sub/2=Up/3=Average/4=Paeth）。"""
    n = len(line)
    if ftype == 0:
        return
    if ftype == 1:
        for i in range(bpp, n):
            line[i] = (line[i] + line[i - bpp]) & 0xFF
    elif ftype == 2:
        for i in range(n):
            line[i] = (line[i] + prev[i]) & 0xFF
    elif ftype == 3:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
    elif ftype == 4:
        for i in range(n):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
            pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            line[i] = (line[i] + pred) & 0xFF
    else:
        raise ValueError("未知 PNG 行过滤类型 %d" % ftype)


def _png_chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _png_flatten_white(src, dst):
    """纯 Python 把 8 位 PNG 的透明通道合成到纯白底（不依赖 Pillow，exe 里也能用）。"""
    blob = Path(src).read_bytes()
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    pos, ihdr, plte, trns, idat = 8, None, None, None, bytearray()
    while pos + 8 <= len(blob):
        size = struct.unpack(">I", blob[pos:pos + 4])[0]
        tag = blob[pos + 4:pos + 8]
        body = blob[pos + 8:pos + 8 + size]
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
        pos += 12 + size
    if not ihdr:
        return False
    width, height, depth, ctype, _comp, _filt, interlace = ihdr
    if depth != 8 or interlace != 0 or ctype not in (3, 4, 6):
        return False                      # 真彩色无 alpha(2)/低位深/隔行：交给 Pillow 或原样
    if ctype == 3 and not plte:
        return False
    nch = {3: 1, 4: 2, 6: 4}[ctype]
    stride = width * nch
    raw = zlib.decompress(bytes(idat))
    if len(raw) < height * (stride + 1):
        return False
    prev = bytearray(stride)
    rows = []
    p = 0
    for _y in range(height):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        _unfilter_scanline(ftype, line, prev, nch)
        prev = line
        rgb = bytearray(width * 3)
        if ctype == 6:                     # RGBA
            for x in range(width):
                r, g, b, a = line[4 * x], line[4 * x + 1], line[4 * x + 2], line[4 * x + 3]
                rgb[3 * x] = (r * a + 255 * (255 - a) + 127) // 255
                rgb[3 * x + 1] = (g * a + 255 * (255 - a) + 127) // 255
                rgb[3 * x + 2] = (b * a + 255 * (255 - a) + 127) // 255
        elif ctype == 4:                   # 灰度 + alpha
            for x in range(width):
                v, a = line[2 * x], line[2 * x + 1]
                c = (v * a + 255 * (255 - a) + 127) // 255
                rgb[3 * x] = rgb[3 * x + 1] = rgb[3 * x + 2] = c
        else:                              # 调色板 + tRNS
            for x in range(width):
                idx = line[x]
                r, g, b = plte[3 * idx], plte[3 * idx + 1], plte[3 * idx + 2]
                a = trns[idx] if (trns and idx < len(trns)) else 255
                rgb[3 * x] = (r * a + 255 * (255 - a) + 127) // 255
                rgb[3 * x + 1] = (g * a + 255 * (255 - a) + 127) // 255
                rgb[3 * x + 2] = (b * a + 255 * (255 - a) + 127) // 255
        rows.append(b"\x00" + bytes(rgb))
    out = (b"\x89PNG\r\n\x1a\n"
           + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + _png_chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
           + _png_chunk(b"IEND", b""))
    Path(dst).write_bytes(out)
    return True


def _flatten_image_on_white(src, dst):
    """把带透明通道的图合成到 #FFFFFF；无需处理或处理不了返回 False。"""
    src, dst = Path(src), Path(dst)
    try:
        from PIL import Image
    except Exception:
        Image = None
    if Image is not None:
        try:
            with Image.open(str(src)) as im:
                has_alpha = (im.mode in ("RGBA", "LA", "PA")
                             or (im.mode == "P" and "transparency" in im.info))
                if has_alpha:
                    rgba = im.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    bg.save(str(dst), "PNG")
                    return True
                return False
        except Exception:
            pass
    if src.suffix.lower() == ".png":
        try:
            return _png_flatten_white(src, dst)
        except Exception:
            return False
    return False


def _publish(tmp_file, base_path):
    """把临时产物放到 base_path；被看图器占用就退到 _2、_3…"""
    for i in range(0, 10):
        cand = base_path if i == 0 else base_path.with_name(
            "%s_%d%s" % (base_path.stem, i, base_path.suffix))
        try:
            os.replace(str(tmp_file), str(cand))
            return cand
        except OSError:
            continue
    cand = base_path.with_name("%s_%d%s" % (base_path.stem, int(time.time()), base_path.suffix))
    os.replace(str(tmp_file), str(cand))
    return cand


def extract_first_image(docx_path, case_id=None):
    """提取 Word 内第一张图片（通常是网络拓扑图）到临时文件。

    * 透明底（Word 导出的黑字透明图）会合成到纯白底，避免深色看图器里糊成一团；
    * 文件名带题号（psasp_topo_<题号>.png），多套题不会互相覆盖；
    * 目标文件被看图器占用时自动改用 _2/_3，不会写失败。
    """
    with zipfile.ZipFile(docx_path, "r") as zf:
        imgs = sorted(
            [n for n in zf.namelist()
             if n.startswith("word/media/") and n.lower().endswith((".png", ".jpg", ".jpeg", ".bmp"))]
        )
        if not imgs:
            return None
        raw = zf.read(imgs[0])
        ext = (Path(imgs[0]).suffix or ".png").lower()

    tag = re.sub(r"[^0-9A-Za-z_-]+", "_", str(case_id or Path(docx_path).stem)).strip("_") or "CUSTOM"
    base = Path(tempfile.gettempdir()) / ("psasp_topo_%s" % tag)

    fd, src_tmp = tempfile.mkstemp(suffix=ext, prefix="psasp_topo_src_")
    os.close(fd)
    Path(src_tmp).write_bytes(raw)
    try:
        fd, out_tmp = tempfile.mkstemp(suffix=".png", prefix="psasp_topo_out_")
        os.close(fd)
        if _flatten_image_on_white(src_tmp, out_tmp):
            return _publish(Path(out_tmp), base.with_suffix(".png"))
        try:
            os.unlink(out_tmp)
        except OSError:
            pass
        fd, raw_tmp = tempfile.mkstemp(suffix=ext, prefix="psasp_topo_out_")
        os.close(fd)
        shutil.copyfile(src_tmp, raw_tmp)
        return _publish(Path(raw_tmp), base.with_suffix(ext))
    finally:
        try:
            os.unlink(src_tmp)
        except OSError:
            pass


def parse_tap_pct(text):
    """解析主变抽头百分比。

    返回 (值, 是否未知)：
        「运行在＋5%抽头」/「抽头在-2.5%」 -> (5.0 / -2.5, False)
        「抽头运行在主抽头」/ 额定抽头 / 中间抽头 -> (0.0, False)
        两者都没有 -> (0.0, True)，交给交互阶段确认
    """
    m = re.search(r"(?:运行在|运行于|抽头(?:运行)?在|位于)\s*([+\-＋－]?\s*\d+(?:\.\d+)?)\s*%",
                  text or "")
    if m:
        return float(_norm_sign(m.group(1))), False
    if re.search(r"(?:主抽头|额定抽头|中间抽头)", text or ""):
        return 0.0, False
    return 0.0, True


def parse_fault_desc(text):
    """从故障描述里取 (故障两站, 百分比)。

    支持三种写法：
        在节点1和节点3的线路50%处…       -> (('Bus1','Bus3'), 50.0)
        #1与#2的线路50%处…               -> (('Bus1','Bus2'), 50.0)
        在节点3和发电厂G的线路40%处…     -> (('Bus3','Bus6'), 40.0)
    返回 (pair, pct)，识别不到返回 (None, None)。
    """
    m = re.search(
        r"(?:节点|#)\s*(\d+)\s*(?:和|与|至|到|及)\s*(?:(?:节点|#)\s*)?(\d+|发电厂\s*G|G)"
        r"\s*的?\s*(?:线路)?\s*[^0-9%\n]{0,4}?([\d.]+)\s*%",
        text or "")
    if not m:
        return None, None
    a = int(m.group(1))
    b_tok = m.group(2)
    b = 6 if "G" in b_tok.upper() else int(re.search(r"\d+", b_tok).group())
    if a == b:
        return None, None
    return ("Bus%d" % min(a, b), "Bus%d" % max(a, b)), float(m.group(3))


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
    # 抽头：先认百分比（含全角＋－）；再认「主抽头/额定抽头/中间抽头」= 0.0%；
    # 两者都没有才留到交互阶段让用户确认，不再静默塞 0.0 报警告。
    tap_pct, tap_unknown = parse_tap_pct(full_text)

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
    # 故障线路：节点X和节点Y / #X与#Y / 节点X和发电厂G 三种写法都认
    fault_pair, fault_pct = parse_fault_desc(tf_desc or full_text)
    fault_i, fault_j = (fault_pair[0][3:], fault_pair[1][3:]) if fault_pair else ("", "")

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
            "line": (f"L{fault_i}{fault_j}_1 ({fault_pair[0]} -> {fault_pair[1]})"
                     if fault_pair else "待核对"),
            "location_pct": fault_pct if fault_pct is not None else 0.0,
            "sequence": [{"t_s": 0.0, "event": tf_desc}] if tf_desc else [],
        },
    }
    if defaults_used:
        cfg["_defaults"] = defaults_used
    if tap_unknown:
        cfg["_tap_unknown"] = True
    return cfg, fault_pair, fault_pct


def _norm_node(tok):
    t = tok.strip().upper().lstrip("#")
    if t in ("G", "BUS6", "6"):
        return 6
    m = re.search(r"(\d+)", t)
    if not m:
        raise ValueError(f"无法识别节点名: {tok}")
    return int(m.group(1))


def _pair_nums(fault_pair):
    """('Bus1','Bus3') -> (1, 3)；也接受 (1,3) / None。"""
    if not fault_pair:
        return None
    out = []
    for x in fault_pair:
        if isinstance(x, int):
            out.append(x)
        else:
            m = re.search(r"\d+", str(x))
            out.append(int(m.group()) if m else None)
    if None in out or out[0] == out[1]:
        return None
    return tuple(sorted(out))


def make_corridor(i_num, j_num, length_km, fault_pair=None, fault_pct=None):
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
    fp = _pair_nums(fault_pair)
    if fp and (i_num, j_num) == fp and fault_pct is not None:
        cor["fault_mark"] = f"{fault_pct:g}% 故障点"
    return cor


def parse_lines_arg(lines_str, fault_pair=None, fault_pct=None):
    cors = []
    for item in lines_str.split(","):
        item = item.strip()
        if not item:
            continue
        m = re.match(r"([#A-Za-z0-9]+)\s*[-–—]\s*([#A-Za-z0-9]+)\s*[:=\s]\s*([\d.]+)", item)
        if not m:
            raise ValueError(f"线路格式不对: '{item}'，应如 '1-2:20'")
        cors.append(make_corridor(_norm_node(m.group(1)), _norm_node(m.group(2)),
                                  m.group(3), fault_pair, fault_pct))
    return cors


def prompt_corridors(fault_pair=None, fault_pct=None):
    print("\n" + "=" * 62)
    print("对照弹出的拓扑图，输入双回线路的「起点 终点 长度(km)」")
    print("  · 每条双回通道只输一次，程序自动生成 _1 / _2 两回")
    print("  · 电厂 G 可写 G 或 6；一行可输多条（逗号/分号隔开）")
    print("  · 示例（虚构，按自己题目拓扑图改）：")
    print("      1 2 15，1 3 18，2 4 14，4 5 16，5 G 22，3 G 25")
    print("  · 一行输一条也行；输完直接回车结束，输入 q 放弃")
    fp = _pair_nums(fault_pair)
    if fp and fault_pct is not None:
        print("  · 暂态故障在 Bus%d—Bus%d 的 %g%% 处，这条通道别忘了输" % (fp[0], fp[1], fault_pct))
    print("=" * 62)
    cors = []
    while True:
        try:
            raw = input(f"  请输入线路（已输 {len(cors)} 条，回车结束，q 放弃）> ").strip()
        except EOFError:
            break
        if raw.lower() in ("q", "quit", "exit"):
            print("  已放弃本次线路输入。")
            return []
        if not raw:
            if cors:
                break
            print("  [!] 还没有任何线路：至少输 1 条，或输入 q 放弃。")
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
            c = make_corridor(i_n, j_n, length, fault_pair, fault_pct)
            cors.append(c)
            print(f"      + [{len(cors)}] {c['prefix']}_1 / {c['prefix']}_2 ({c['i_bus']} -> {c['j_bus']}, {c['length_km']} km)")
    return cors


def ask_tap_pct(cfg):
    """Word 里既没有百分比也没有「主抽头」时，交互确认一次（回车=0.0%）。"""
    if not cfg.get("_tap_unknown"):
        return None
    trs = cfg.get("transformers") or []
    cur = trs[0].get("tap_pct", 0.0) if trs else 0.0
    print("\n  题目里没写主变抽头（也没找到「主抽头 / 额定抽头 / 中间抽头」）。")
    print("  多数题目就是主抽头 = 0.0%；若题目另给了百分比请照实填。")
    while True:
        try:
            raw = input("  主变抽头%%（回车=%.1f，可输 +5 / -2.5）：" % cur).strip()
        except EOFError:
            raw = ""
        if not raw:
            val = cur
            break
        try:
            val = float(_norm_sign(raw.replace("%", "").replace("％", "")))
            break
        except ValueError:
            print("  [!] 不是数字，示例：0 / 5 / -2.5")
    for t in trs:
        t["tap_pct"] = val
    cfg.pop("_tap_unknown", None)
    print("  主变抽头 = %+.1f%%" % val)
    return val


def assume_default_tap(cfg):
    """非交互路径（--lines）下抽头未知时的兜底：0.0% 并明确告知。"""
    if not cfg.get("_tap_unknown"):
        return None
    for t in cfg.get("transformers") or []:
        t["tap_pct"] = 0.0
    cfg.pop("_tap_unknown", None)
    print("  [!] 题目未写明主变抽头，非交互模式按 0.0% 处理（如需其他值请改 case JSON 的 tap_pct）")
    return 0.0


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

    cfg, fault_pair, fault_pct = parse_docx(docx_path)

    print(f"[OK] 已从 Word 自动提取 90% 参数（题号: {cfg['case_id']}）:")
    print(f"  · 基准电压 : {cfg['base']['UB_HV_kV']} kV / {cfg['base']['UB_LV_kV']} kV")
    print(f"  · 负荷站点 : {len(cfg['loads']['items'])} 个（最小负荷系数 {cfg['loads']['min_load_factor']}）")
    print(f"  · 发电机组 : {len(cfg['generators']['units'])} 台（裕度 {cfg['generators']['reserve_ratio']*100:.0f}%, 厂用电 {cfg['generators']['aux_power_ratio']*100:.0f}%）")
    t0 = cfg["transformers"][0] if cfg["transformers"] else {}
    tap_note = "（待确认）" if cfg.get("_tap_unknown") else ""
    print(f"  · 升压主变 : {len(cfg['transformers'])} 台（Vs%={t0.get('Vs_pct')}%, 抽头 {t0.get('tap_pct',0):+.1f}%{tap_note}）")
    print(f"  · 平衡节点 : Xd'={cfg['slack']['Xdp_pu']}, Tj={cfg['slack']['Tj_s']} s")

    if cfg.get("_defaults"):
        print(f"  [!] 注意：以下字段在 Word 中未匹配到，已使用默认值（请务必核对 JSON）：")
        print("      " + "，".join(cfg["_defaults"]))

    if args.lines:
        assume_default_tap(cfg)
        cfg["corridors"] = parse_lines_arg(args.lines, fault_pair, fault_pct)
    else:
        ask_tap_pct(cfg)
        if not args.no_open:
            img = extract_first_image(docx_path, cfg.get("case_id"))
            if img and sys.platform == "win32":
                print(f"[*] 正在打开 Word 中的拓扑图供对照: {img}")
                os.startfile(str(img))
        cfg["corridors"] = prompt_corridors(fault_pair, fault_pct)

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
