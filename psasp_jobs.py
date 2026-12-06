#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PSASP 7.4 一键写入计算作业配置（N-1 / N-2 + 三相短路 + 暂态稳定故障序列）
==========================================================================

无需在 PSASP 界面里手工点选 15 个 N-1、6 组 N-2、国标短路条件和 4 段暂态故障：
直接基于已算好的大方式潮流作业（默认 作业_1），一键写入以下全部作业表并自动重建 MyISAM 索引：
  1. 静态安全分析 : N1_Check (全网 N-1) + N2_Check (自动配对全部同塔双回 N-2) + 越限监视阈值
  2. 三相短路     : 作业1 (基于方案 -> 作业_1, ABC 全网母线, 国标 GB/T 15544 C=1.1)
  3. 暂态稳定     : 作业_1 (总时长 + 故障线路/位置 K% + 多段短路与切线故障序列)
                    + 自动勾选「发电机功角」输出变量 (st_out.Variable=1 + st_var_inf)，算完即可出曲线

安全机制:
  - 默认预演（dry-run），加 --yes 才写盘
  - 写入前检查 PSASP 已关闭、mysql_psasp 服务已停止（端口 3308 空闲）
  - 自动备份全部涉及的 .frm/.MYD/.MYI 到 backups/before_jobs_<时间戳>/
  - 写入后自动调用 myisamchk.exe -r 全量重建 .MYI 并 -c 校验，确保索引一致

用法:
  预演（按题目 JSON 自动解析暂态故障 + 自动配对全网双回 N-2）:
      python psasp_jobs.py --db "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db" --case cases/case_DEMO.json

  正式写入（需先关 PSASP 并 net stop mysql_psasp）:
      python psasp_jobs.py --db "D:\\Program Files (x86)\\PSASP7\\.program\\DEMO_Grid\\db" --case cases/case_DEMO.json --yes

  也可手工指定暂态故障序列（不依赖 JSON）:
      python psasp_jobs.py --db "<db>" --fault-line L36_1 --fault-pct 50 --duration 10 --faults "2.0-2.2:ABG,2.5-2.8:ABG,2.8-10.0:OPEN" --yes
"""

import argparse
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from collections import defaultdict
from itertools import combinations
from pathlib import Path

MYSQL_TYPES = {
    1: "TINY", 2: "SHORT", 3: "INT", 4: "FLOAT",
    5: "DOUBLE", 8: "BIGINT", 254: "CHAR",
}


def _discover_mysql_conf():
    """从 PSASP_HOME / 注册表 / 常见安装目录读取 MYSQL_INSTALL_DIR.TXT 的 (mysql_dir, port)。"""
    cands = []
    env_home = os.environ.get("PSASP_HOME")
    if env_home:
        cands.append(Path(env_home))
    try:
        import winreg
        for p in (r"SOFTWARE\WOW6432Node\PSASP", r"SOFTWARE\PSASP"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, p) as k:
                        v, _ = winreg.QueryValueEx(k, "Install_Dir")
                        if v:
                            cands.append(Path(v))
                except OSError:
                    pass
    except ImportError:
        pass
    for drive in "CDEFGH":
        for sub in (r"Program Files (x86)\PSASP7", r"Program Files\PSASP7", "PSASP7", "PSASP"):
            cands.append(Path(f"{drive}:\\{sub}"))
    mysql_dir, port = None, 3308
    for root in cands:
        conf = root / "MYSQL_INSTALL_DIR.TXT"
        if conf.exists():
            for line in conf.read_bytes().decode("gbk", "replace").splitlines():
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip().lower(), v.strip()
                if k == "path" and v:
                    mysql_dir = Path(v)
                elif k == "port":
                    try:
                        port = int(v)
                    except ValueError:
                        pass
            break
    if os.environ.get("PSASP_PORT"):
        try:
            port = int(os.environ["PSASP_PORT"])
        except ValueError:
            pass
    return mysql_dir, port


def find_myisamchk(mysql_dir=None):
    if mysql_dir:
        p = Path(mysql_dir) / "bin" / "myisamchk.exe"
        if p.exists():
            return p
    m_dir, _ = _discover_mysql_conf()
    if m_dir:
        p = m_dir / "bin" / "myisamchk.exe"
        if p.exists():
            return p
    for drive in "CDEFGH":
        for sub in (r"mysql_psasp\bin\myisamchk.exe",
                    r"Program Files (x86)\PSASP7\MYSQL\bin\myisamchk.exe",
                    r"Program Files\PSASP7\MYSQL\bin\myisamchk.exe"):
            p = Path(f"{drive}:\\{sub}")
            if p.exists():
                return p
    hit = shutil.which("myisamchk")
    return Path(hit) if hit else None


def parse_frm(frm_path):
    """直接从 MySQL 5.0 .frm 文件解析精确记录长度与全部列偏移。"""
    b = frm_path.read_bytes()
    reclen = struct.unpack_from("<H", b, 16)[0]
    ms = list(re.finditer(rb"\xff([A-Za-z_][A-Za-z0-9_]*(?:\xff[A-Za-z_][A-Za-z0-9_]*){2,})\xff", b))
    m = ms[-1]
    names = [x.decode("ascii") for x in m.group(1).split(b"\xff")]
    desc_start = m.start() - len(names) * 17
    cols = {}
    for i, name in enumerate(names):
        d = b[desc_start + i * 17 : desc_start + (i + 1) * 17]
        flen = d[3] | (d[4] << 8)
        recpos = (d[5] | (d[6] << 8) | (d[7] << 16)) - 1
        ftype = MYSQL_TYPES.get(d[13], f"T{d[13]}")
        cols[name] = (ftype, flen, recpos)
    return reclen, cols


def read_table(db, tbl):
    reclen, cols = parse_frm(db / f"{tbl}.frm")
    myd = (db / f"{tbl}.MYD").read_bytes()
    rows = []
    for i in range(len(myd) // reclen):
        rec = myd[i * reclen : (i + 1) * reclen]
        if rec[0] == 0:
            continue
        row = {"__raw__": bytes(rec)}
        for name, (typ, flen, off) in cols.items():
            if off < 0 or off >= reclen:
                continue
            if typ == "INT" and off + 4 <= reclen:
                row[name] = struct.unpack_from("<i", rec, off)[0]
            elif typ == "SHORT" and off + 2 <= reclen:
                row[name] = struct.unpack_from("<h", rec, off)[0]
            elif typ == "TINY" and off + 1 <= reclen:
                row[name] = struct.unpack_from("<b", rec, off)[0]
            elif typ == "DOUBLE" and off + 8 <= reclen:
                row[name] = struct.unpack_from("<d", rec, off)[0]
            elif typ == "FLOAT" and off + 4 <= reclen:
                row[name] = struct.unpack_from("<f", rec, off)[0]
            elif typ == "CHAR":
                row[name] = rec[off : off + flen].rstrip(b"\x00 ").decode("gbk", "replace")
        rows.append(row)
    return reclen, cols, rows


def pack_record(reclen, cols, values, template=None, hdr_hex=None):
    """按 .frm 定义将字段字典编码为定长 MyISAM 记录（正确设置记录有效位与 NULL 位图）。"""
    if template is not None and len(template) == reclen:
        buf = bytearray(template)
    else:
        buf = bytearray(reclen)
        # CHAR 字段用空格初始化
        for name, (typ, flen, off) in cols.items():
            if typ == "CHAR" and 0 <= off and off + flen <= reclen:
                buf[off : off + flen] = b" " * flen
        # 设置 MyISAM 记录头 + NULL 位图（位0=1表示有效，其余列位=0表示非NULL）
        first_off = min(off for _, _, off in cols.values())
        if hdr_hex:
            hb = bytes.fromhex(hdr_hex)
            buf[: len(hb)] = hb
        else:
            buf[0] = 0xFF if first_off == 1 else 0x01
            for k in range(1, first_off):
                buf[k] = 0x00

    for name, val in values.items():
        if name not in cols:
            continue
        typ, flen, off = cols[name]
        if typ == "INT":
            struct.pack_into("<i", buf, off, int(val))
        elif typ == "SHORT":
            struct.pack_into("<h", buf, off, int(val))
        elif typ == "TINY":
            struct.pack_into("<b", buf, off, int(val))
        elif typ == "DOUBLE":
            struct.pack_into("<d", buf, off, float(val))
        elif typ == "FLOAT":
            struct.pack_into("<f", buf, off, float(val))
        elif typ == "CHAR":
            raw = str(val).encode("gbk", "replace")[:flen].ljust(flen, b" ")
            buf[off : off + flen] = raw
    return bytes(buf)


def psasp_running():
    """三态检测 PSASP.exe：True 运行中 / False 未运行 / None 检测失败（安全起见阻止写入）。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq PSASP.exe"], capture_output=True, timeout=10)
        if r.returncode != 0:
            return None
        return b"psasp.exe" in (r.stdout or b"").lower()
    except Exception:
        return None


def port_open(port=None):
    """三态检测 MySQL 端口：True 监听中 / False 拒绝连接 / None 超时不确定。"""
    if port is None:
        _, port = _discover_mysql_conf()
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.6):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def parse_faults_cli(faults_str):
    """解析 '2.0-2.2:ABG,2.5-2.8:ABG,2.8-10.0:OPEN' 为标准故障段列表。"""
    segs = []
    for part in faults_str.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"([\d.]+)\s*-\s*([\d.]+)\s*:\s*([A-Za-z,]+)", part)
        if not m:
            raise ValueError(f"故障段格式不对: '{part}'，应如 '2.0-2.2:ABG'")
        t1, t2, kind = float(m.group(1)), float(m.group(2)), m.group(3).upper().replace(",", "")
        segs.append((t1, t2, kind))
    return segs


def infer_faults_from_case(case_cfg):
    """从 case_XX.json 的 transient_fault 自动提取总时长、故障线路、K% 与故障段列表。"""
    tf = case_cfg.get("transient_fault") or {}
    duration = float(tf.get("duration_s", 10.0))
    line_raw = str(tf.get("line", ""))
    m_line = re.search(r"(L\d+_\d+)", line_raw)
    fault_line = m_line.group(1) if m_line else ""
    fault_pct = int(round(float(tf.get("location_pct", 50.0))))

    seq = tf.get("sequence") or []
    # 情况 1: 结构化 sequence [{"t_s": 2.0, "event": "..."}, ...]（至少 4 个时刻）
    if len(seq) >= 4 and all(s.get("t_s", 0) > 0 for s in seq):
        times = [float(s["t_s"]) for s in seq]
        descs = [str(s.get("event", "")) for s in seq]
        def _kind(txt):
            if "单相" in txt or "A,G" in txt or "AG" in txt:
                return "AG"
            if "三相" in txt or "ABC" in txt:
                return "ABC"
            if "两相接地" in txt or "AB,G" in txt or "ABG" in txt:
                return "ABG"
            if "两相" in txt or "AB" in txt:
                return "AB"
            return "ABG"
        segs = [
            (times[0], times[1], _kind(descs[0])),
            (times[2], times[3], _kind(descs[2])),
            (times[3], duration, "OPEN"),
        ]
        return duration, fault_line, fault_pct, segs

    # 情况 2: 整段中文描述（来自 docx_to_json.py）
    text = " ".join(str(s.get("event", "")) for s in seq)
    ts = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*s", text)]
    if len(ts) >= 4:
        k1 = "AG" if "单相" in text[:text.find(str(int(ts[2])) if ts[2].is_integer() else str(ts[2]))] else "ABG"
        k2 = "ABG" if "两相接地" in text else ("ABC" if "三相" in text else "AG")
        segs = [
            (ts[0], ts[1], k1),
            (ts[2], ts[3], k2),
            (ts[3], duration, "OPEN"),
        ]
        return duration, fault_line, fault_pct, segs

    return duration, fault_line, fault_pct, []


def discover_generators(db, lf_no=1):
    """读取基准潮流作业快照（ls5_n，回退 cdb_generat）里的全部发电机，返回 (names, ref)。

    功角输出变量要覆盖**全部**发电机（含停机的），与 PSASP「输出信息」里列出的
    G0..Gn 一致；排序按参考机优先、再按名字尾部数字。
    """
    rows = []
    for tbl in (f"ls5_{lf_no}", "cdb_generat"):
        if (db / f"{tbl}.frm").exists() and (db / f"{tbl}.MYD").exists():
            try:
                _, _, r = read_table(db, tbl)
                if r:
                    rows = r
                    break
            except Exception:
                pass
    if not rows:
        return [], ""
    seen = set()
    gens = []
    for r in rows:
        name = (r.get("ID_Name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        gens.append(r)
    if not gens:
        return [], ""
    ref = None
    for r in gens:                                  # 1) 明确叫 G0
        if r["ID_Name"].upper() == "G0":
            ref = r["ID_Name"]
            break
    if ref is None:                                 # 2) 节点类型 = 平衡机
        for r in gens:
            if r.get("Mode_Ctrl") == 0:
                ref = r["ID_Name"]
                break
    if ref is None:                                 # 3) Tj 最大
        ref = max(gens, key=lambda r: float(r.get("Tj", 0.0) or 0.0))["ID_Name"]

    def _num(n):
        m = re.search(r"(\d+)\s*$", n)
        return int(m.group(1)) if m else 10 ** 6

    gens.sort(key=lambda r: (r["ID_Name"] != ref, _num(r["ID_Name"]), r["ID_Name"]))
    return [r["ID_Name"] for r in gens], ref


def build_st_var_rows(cols, reclen, st_case_no, gen_names, ref_gen, id_start=1):
    """生成 st_var_inf 记录：为每台发电机添加相对参考机的「发电机功角」输出变量。

    id_start 用于多作业共存时避开已有记录的主键；单作业时从 1 开始（与 PSASP 一致）。
    """
    rows = []
    for idx, gname in enumerate(gen_names, start=1):
        vals = {
            "ID": id_start + idx - 1,
            "Case_No": st_case_no,
            "Coord_ID": 1,
            "Coord_Name": "发电机功角",
            "Coord_Mont": 0,
            "Var_ID": idx,
            "ID_Name": gname,
            "ID_Name2": ref_gen,
            "ID_Type": -1,
            "Type": 1,
            "Sub_Type": 0,
            "Var_Name": f"{gname}_{ref_gen}(deg.)",
            "IsAnalysis": 0,
        }
        rows.append(pack_record(reclen, cols, vals, hdr_hex="fd"))
    return rows


def build_fault_rows(cols, reclen, st_case_no, fault_line, fault_pct, segs):
    rows = []
    for idx, (t1, t2, kind) in enumerate(segs, start=1):
        vals = {
            "ID": idx,
            "Case_No": st_case_no,
            "Valid": 1,
            "ID_Name": fault_line,
            "ID_Type": 6,  # 交流线
            "T_Start": t1,
            "T_End": t2,
        }
        if kind == "OPEN":
            vals.update({
                "Locate": 0, "Name": "",
                "A": 1, "B": 1, "C": 1, "Open": 1,
                "R_Fault": 99999.9, "X_Fault": 99999.9,
            })
        else:
            vals.update({
                "Locate": int(fault_pct),
                "Name": f"{fault_line}_{int(fault_pct)}",
                "Short": 1,
                "A": 1 if "A" in kind else 0,
                "B": 1 if "B" in kind else 0,
                "C": 1 if "C" in kind else 0,
                "Ground": 1 if "G" in kind else 0,
            })
        rows.append(pack_record(reclen, cols, vals))
    return rows


def resource_dir():
    """内置模板目录：打包后在 _MEIPASS/templates，源码运行在脚本同级 templates。"""
    bases = []
    if getattr(sys, "_MEIPASS", None):
        bases.append(Path(sys._MEIPASS))
    bases.append(Path(__file__).resolve().parent)
    for b in bases:
        for cand in (b / "templates", b):
            try:
                if (cand / "sa_case.frm").exists():
                    return cand
            except OSError:
                continue
    return None


def ensure_table_schema(db, tbl):
    """PSASP 7.4 的 sa_* 表首次打开静态安全分析时才建表。
    缺表时先补结构：优先内置模板，再退回同级工程拷贝。"""
    if (db / f"{tbl}.frm").exists():
        return True
    tpl = resource_dir()
    if tpl and (tpl / f"{tbl}.frm").exists():
        shutil.copy2(tpl / f"{tbl}.frm", db / f"{tbl}.frm")
        if (tpl / f"{tbl}.MYI").exists():
            shutil.copy2(tpl / f"{tbl}.MYI", db / f"{tbl}.MYI")
        (db / f"{tbl}.MYD").write_bytes(b"")
        print(f"[*] 已用内置模板补齐空表结构: {tbl}")
        return True
    prog_root = db.parent.parent  # .program
    if prog_root.is_dir():
        for cand in sorted(prog_root.iterdir()):
            src_db = cand / "db"
            if src_db == db or not (src_db / f"{tbl}.frm").exists():
                continue
            shutil.copy2(src_db / f"{tbl}.frm", db / f"{tbl}.frm")
            if (src_db / f"{tbl}.MYI").exists():
                shutil.copy2(src_db / f"{tbl}.MYI", db / f"{tbl}.MYI")
            (db / f"{tbl}.MYD").write_bytes(b"")
            print(f"[*] 自动从 {cand.name} 补齐缺失的空表结构: {tbl}")
            return True
    return False


def list_lf_jobs(db):
    """返回工程 lf_case 中所有非空潮流作业名列表。"""
    db = Path(db)
    if not (db / "lf_case.MYD").exists():
        return []
    _, _, lf_rows = read_table(db, "lf_case")
    return [r.get("Case_Name") for r in lf_rows if r.get("Case_Name")]


def run_jobs(db, case=None, lf_job="作业_1", duration=None, fault_line=None,
             fault_pct=None, faults=None, line_limit=80, write=False,
             backup_root=None, quiet=False, force=False, myisamchk_exe=None, port=None):
    """预演或写入作业表。返回 0 成功；2 参数/数据问题；3 PSASP 未关；4 服务未停；5 缺 myisamchk；6 索引失败。"""
    db = Path(db)
    if not (db / "lf_case.MYD").exists():
        print(f"[x] 找不到 {db / 'lf_case.MYD'}，请检查工程 db 路径。")
        return 2

    _, _, lf_rows = read_table(db, "lf_case")
    lf_no = None
    for r in lf_rows:
        if r.get("Case_Name") == lf_job:
            lf_no = r["Case_No"]
            break
    if lf_no is None:
        avail = [r.get("Case_Name") for r in lf_rows if r.get("Case_Name")]
        print(f"[x] 在 lf_case 中找不到潮流作业 '{lf_job}'，当前已有: {avail}")
        return 2

    _, _, ac_rows = read_table(db, "cdb_acline")
    pairs = defaultdict(list)
    for r in ac_rows:
        if r.get("Valid", 1) == 0:
            continue
        key = tuple(sorted((r["I_Name"], r["J_Name"])))
        pairs[key].append(r)
    n2_groups = []
    for grp in pairs.values():
        if len(grp) == 2:
            n2_groups.append(grp)
        elif len(grp) > 2:
            print(f"[!] {grp[0]['I_Name']} <-> {grp[0]['J_Name']} 有 {len(grp)} 回并联线，按两两组合生成 N-2。")
            for pair2 in combinations(grp, 2):
                n2_groups.append(list(pair2))

    dur, fline, fpct, segs = 10.0, "", 50, []
    if case:
        try:
            cfg = json.loads(Path(case).read_text(encoding="utf-8-sig"))
        except Exception as e:
            print(f"[x] 读不了题目 JSON（{case}）：{e}")
            return 2
        dur, fline, fpct, segs = infer_faults_from_case(cfg)
    if duration is not None:
        dur = duration
    if fault_line:
        fline = fault_line
    if fault_pct is not None:
        fpct = fault_pct
    if faults:
        segs = parse_faults_cli(faults)

    myisamchk = Path(myisamchk_exe) if myisamchk_exe else find_myisamchk()
    if not myisamchk or not myisamchk.exists():
        print("[x] 找不到 myisamchk.exe（需重建 .MYI 索引），无法写入作业表。")
        return 5

    # 预演检查已有作业（提示整表覆盖影响）
    existing_notes = []
    for tbl, label in (("sa_case", "静态安全"), ("sc_case", "短路"), ("st_case", "暂稳")):
        if (db / f"{tbl}.MYD").exists() and (db / f"{tbl}.frm").exists():
            try:
                _, _, erows = read_table(db, tbl)
                enames = [r.get("Case_Name") for r in erows if r.get("Case_Name")]
                if enames:
                    existing_notes.append(f"{label}已有作业 {enames}")
            except Exception:
                pass

    gen_names, ref_gen = discover_generators(db, lf_no)

    if not quiet:
        print(f"目标工程库 : {db}")
        print(f"基准潮流   : {lf_job} (Case_No = {lf_no})")
        if existing_notes:
            print("[!] 注意：写入将覆盖以下已有作业表记录 -> " + "；".join(existing_notes))
        print("\n将要写入以下 4 项计算作业配置：")
        print(f"  [1] 静态安全 N1_Check : 全网 N-1（线路/主变监视阈值 {line_limit}%）")
        print(f"  [2] 静态安全 N2_Check : 自动识别 {len(n2_groups)} 组同塔双回开断：")
        for idx, grp in enumerate(n2_groups, 1):
            names = " + ".join(x["ID_Name"] for x in grp)
            print(f"        方案 {idx}: {names} ({grp[0]['I_Name']} <-> {grp[0]['J_Name']})")
        print(f"  [3] 三相短路 作业1    : 基于方案 -> {lf_job}, ABC 全网母线, 国标 GB/T 15544 (C=1.1)")
        if fline and segs:
            print(f"  [4] 暂态稳定 作业_1   : 总时长 {dur}s, 步长 0.01s, 线路 {fline} ({fpct}%)")
            for s_i, (t1, t2, k) in enumerate(segs, 1):
                print(f"        故障段 {s_i}: {t1}s -> {t2}s  [{k}]")
            if gen_names and ref_gen:
                print(f"        输出变量: 发电机功角 {', '.join(gen_names)}（参考机 {ref_gen}，算完可直接出曲线）")
        else:
            print("  [4] 暂态稳定          : （未提供故障线路/序列，跳过写入 st_case / st_fault）")

    if not write:
        print("\n这是预演（dry-run），未改动任何文件。")
        return 0

    if not force:
        pr = psasp_running()
        if pr is True:
            print("[x] 检测到 PSASP.exe 正在运行！请先关闭 PSASP 再写入。")
            return 3
        if pr is None:
            print("[x] 无法确认 PSASP.exe 是否已关闭（tasklist 失败），安全起见已拒绝写入。")
            return 3
        po = port_open(port)
        if po is True:
            print(f"[x] 检测到 MySQL 服务(端口 {port or _discover_mysql_conf()[1]})仍在运行！请先停止服务。")
            return 4

    target_tables = ["sa_case", "sa_overlimit", "sa_outcase", "sc_case", "sc_calcon"]
    if fline and segs:
        target_tables += ["st_case", "st_fault", "st_out", "st_var_inf"]
    root = Path(backup_root) if backup_root else Path(__file__).resolve().parent / "backups"
    bak_dir = root / f"before_jobs_{time.strftime('%Y%m%d_%H%M%S')}"
    bak_dir.mkdir(parents=True, exist_ok=True)
    existed_before = {}
    for t in target_tables:
        existed_before[t] = any((db / f"{t}{ext}").exists() for ext in (".frm", ".MYD", ".MYI"))
        for ext in (".frm", ".MYD", ".MYI"):
            src = db / f"{t}{ext}"
            if src.exists():
                shutil.copy2(src, bak_dir / src.name)
    print(f"\n[*] 已备份 {len(target_tables)} 张表到: {bak_dir}")

    now_d = time.strftime("%Y/%m/%d")
    now_t = time.strftime("%H:%M:%S")
    now_d8 = time.strftime("%Y%m%d")
    now_t6 = time.strftime("%H%M%S")
    written_tables = []

    def _rollback_all():
        for t in target_tables:
            if existed_before.get(t):
                for ext in (".frm", ".MYD", ".MYI"):
                    bsrc = bak_dir / f"{t}{ext}"
                    if bsrc.exists():
                        shutil.copy2(bsrc, db / bsrc.name)
            else:
                for ext in (".frm", ".MYD", ".MYI"):
                    p = db / f"{t}{ext}"
                    if p.exists():
                        p.unlink()

    try:
        sa_ready = all(ensure_table_schema(db, t) for t in ("sa_case", "sa_overlimit", "sa_outcase"))
        if sa_ready:
            rl, cols = parse_frm(db / "sa_case.frm")
            sa_rows = [
                pack_record(rl, cols, {
                    "ID": 1, "Case_No": 1, "Case_Name": "N1_Check",
                    "Case_Lf": lf_no, "Scheme_Type": 1, "OverLimit": 1,
                    "Cal_Date": now_d, "Cal_Time": now_t,
                }, hdr_hex="01fc"),
                pack_record(rl, cols, {
                    "ID": 2, "Case_No": 2, "Case_Name": "N2_Check",
                    "Case_Lf": lf_no, "Scheme_Type": 2, "OverLimit": 1,
                    "Cal_Date": now_d, "Cal_Time": now_t,
                }, hdr_hex="01fc"),
            ]
            (db / "sa_case.MYD").write_bytes(b"".join(sa_rows))

            rl, cols = parse_frm(db / "sa_overlimit.frm")
            ov_rows = [
                pack_record(rl, cols, {
                    "Case_No": cno, "WatchBus": 1, "MaxBus": 20,
                    "WatchLine": 1, "LineLimit": line_limit, "MaxLine": 50,
                    "WatchTrans": 1, "TransLimit": line_limit, "MaxTrans": 20,
                }, hdr_hex="01f0")
                for cno in (1, 2)
            ]
            (db / "sa_overlimit.MYD").write_bytes(b"".join(ov_rows))

            rl, cols = parse_frm(db / "sa_outcase.frm")
            out_rows = []
            rec_id = 1
            for out_no, grp in enumerate(n2_groups, start=1):
                for line in grp:
                    out_rows.append(pack_record(rl, cols, {
                        "ID": rec_id, "Case_No": 2, "Out_No": out_no,
                        "ID_Name": line["ID_Name"], "Type": 6, "subType": -1,
                        "I_Name": line["I_Name"], "J_Name": line["J_Name"],
                        "Id_No": line.get("ID_No", 0), "Vlevel": 230.0, "RATIO": 100,
                    }, hdr_hex="01f0"))
                    rec_id += 1
            (db / "sa_outcase.MYD").write_bytes(b"".join(out_rows))
            written_tables += ["sa_case", "sa_overlimit", "sa_outcase"]
        else:
            print("[!] 当前工程尚未初始化静态安全分析表(sa_case)，已跳过 N-1/N-2。")

        if all(ensure_table_schema(db, t) for t in ("sc_case", "sc_calcon")):
            rl, cols = parse_frm(db / "sc_case.frm")
            sc_row = pack_record(rl, cols, {
                "Case_No": 1, "Case_Name": "作业1", "Scheme": "1", "Case_Lf": lf_no,
                "Function": 1, "Type_Fault": 1, "All_Fault": 1, "Voltage": -1,
                "Simple_F": 1, "Scneirong": 1, "Scfangshi": 31,
                "Date": now_d8, "Time": now_t6, "CalcMethod": 2,
            }, hdr_hex="010000")
            (db / "sc_case.MYD").write_bytes(sc_row)

            rl, cols = parse_frm(db / "sc_calcon.frm")
            scc_row = pack_record(rl, cols, {
                "ID": 1, "Case_No": 1, "Tc": 1, "Tncp": 1, "Tngp": 1,
                "Tnk": 1, "Tnb": 1, "C": 1.1, "Tgb": 1, "TIks": 1,
                "T": 0.02, "TLoad": 1, "TLoadM": 1,
            }, hdr_hex="f9")
            (db / "sc_calcon.MYD").write_bytes(scc_row)
            written_tables += ["sc_case", "sc_calcon"]
        else:
            print("[!] 当前工程尚未初始化短路表(sc_case)，已跳过三相短路作业。")

        if fline and segs:
            if all(ensure_table_schema(db, t) for t in ("st_case", "st_fault")):
                rl, cols, existing_st = read_table(db, "st_case")
                tmpl_raw = existing_st[0]["__raw__"] if existing_st else None
                st_rows = []
                if tmpl_raw and existing_st[0].get("Case_No", 0) == 0:
                    st_rows.append(tmpl_raw)
                st_rows.append(pack_record(rl, cols, {
                    "ID": 2, "Case_Name": "作业_1", "Case_No": 1, "Case_LF": lf_no,
                    "T_Total": dur, "DT_Step": 0.01, "Ctrl_Fault": 1,
                    "Calculate": -1.0, "CAL_DATE": now_d, "CAL_TIME": now_t,
                    "Nfault": len(segs), "RTRatio": 100, "MNetwork": 1,
                    "MctrlNodeNo": -1, "MCommNet": 1, "Eps": 0.0005,
                    "Ctrl_SOT": 1, "Gv3": 0.7, "Gv4": 1.5, "Gv5": 0.5,
                }, template=tmpl_raw))
                (db / "st_case.MYD").write_bytes(b"".join(st_rows))

                rl, cols = parse_frm(db / "st_fault.frm")
                sf_rows = build_fault_rows(cols, rl, 1, fline, fpct, segs)
                (db / "st_fault.MYD").write_bytes(b"".join(sf_rows))
                written_tables += ["st_case", "st_fault"]

                # 自动勾选「发电机功角」输出变量（st_out.Variable=1 + st_var_inf），
                # 这样 PSASP 跑完暂稳就会直接生成 Result\0001STOUT0000.DDD，「直接方式输出」立即可出图。
                if gen_names and ref_gen and all(ensure_table_schema(db, t) for t in ("st_out", "st_var_inf")):
                    rl_o, cols_o, existing_so = read_table(db, "st_out")
                    tmpl_so = existing_so[0]["__raw__"] if existing_so else None
                    # PSASP 自己配置时是把占位行（Case_No=1/ID=1）换掉、用 max(ID)+1 新建一条；
                    # 其它 Case_No 的输出作业原样保留，不被覆盖。
                    keep_so = [r for r in existing_so if r.get("Case_No") != 1]
                    same_so = [r for r in existing_so if r.get("Case_No") == 1]
                    done = [r for r in same_so if r.get("Variable") == 1]
                    if done:                                   # 已经是配好的输出作业：沿用 ID，重复跑不漂移
                        new_id = done[0].get("ID", 2)
                    else:                                      # 替换占位行：与 PSASP 一样取 max+1
                        new_id = max([r.get("ID", 0) for r in existing_so] or [1]) + 1
                    so_row = pack_record(rl_o, cols_o, {
                        "ID": new_id, "Case_No": 1, "AnaFunc": 3, "LAnaMon": 1,
                        "Fault_120": 0, "Variable": 1, "Bus_120": 0,
                        "MDTLF": 0, "MDTOut": 0, "MDTFau": 1,
                        "DTLF": 0.0, "DTOUT": 100.0, "DTFau": 50.0,
                        "DTMON": 0.0, "DTMRef": 0.0,
                    }, template=tmpl_so, hdr_hex="ff")
                    (db / "st_out.MYD").write_bytes(
                        b"".join([r["__raw__"] for r in keep_so] + [so_row]))

                    rl_v, cols_v, existing_sv = read_table(db, "st_var_inf")
                    keep_sv = [r for r in existing_sv if r.get("Case_No") != 1]
                    same_sv = [r for r in existing_sv if r.get("Case_No") == 1]
                    if same_sv:                                # 重复跑：沿用原有 ID 区间
                        next_id = min(r.get("ID", 1) for r in same_sv)
                    else:
                        next_id = max([r.get("ID", 0) for r in keep_sv] or [0]) + 1
                    sv_rows = build_st_var_rows(cols_v, rl_v, 1, gen_names, ref_gen,
                                                id_start=next_id)
                    (db / "st_var_inf.MYD").write_bytes(
                        b"".join([r["__raw__"] for r in keep_sv] + sv_rows))
                    written_tables += ["st_out", "st_var_inf"]
                else:
                    print("[!] 缺少 st_out / st_var_inf 表结构，已跳过「发电机功角」输出变量配置")
            else:
                print("[!] 当前工程尚未初始化暂稳表(st_case)，已跳过暂态稳定作业。")

        # 必须用 -r 全量重建：.MYD 被整表重写后，旧 .MYI 里的删除链已失效，
        # -rq 的快速恢复会顺着旧删除链报 “record at pos 0 is not remove-marked” 并中止。
        print("[*] 正在用 myisamchk -r 重建 MyISAM 索引 ...")
        for t in written_tables:
            r = subprocess.run([str(myisamchk), "-r", str(db / f"{t}.MYI")],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"{t} 索引重建失败:\n{r.stderr}")
            c = subprocess.run([str(myisamchk), "-c", str(db / f"{t}.MYI")],
                               capture_output=True, text=True)
            if c.returncode != 0:
                raise RuntimeError(f"{t} 索引校验失败:\n{c.stderr}")
    except BaseException as e:
        print(f"[x] 作业写入出错，正在自动回滚全部表：{e}")
        _rollback_all()
        print(f"[*] 已全部回滚到备份：{bak_dir}")
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        return 6

    print(f"[√] 全部 {len(written_tables)} 张作业表写入并重建索引完成！")
    return 0


def main():
    ap = argparse.ArgumentParser(description="PSASP 7.4 一键写入 N-1/N-2、国标三相短路与暂态稳定故障作业")
    ap.add_argument("--db", required=True, help="目标 PSASP 工程的 db 目录")
    ap.add_argument("--case", help="题目 JSON 文件路径（用于自动读取暂态故障序列）")
    ap.add_argument("--lf-job", default="作业_1", help="基准大方式潮流作业名（默认 作业_1）")
    ap.add_argument("--duration", type=float, help="暂态仿真总时长(s)，覆盖 JSON")
    ap.add_argument("--fault-line", help="暂态故障线路名（如 L36_1），覆盖 JSON")
    ap.add_argument("--fault-pct", type=int, help="故障位置 K%%（如 40），覆盖 JSON")
    ap.add_argument("--faults", help="故障序列，如 '2.0-2.2:ABG,2.5-2.8:ABG,2.8-10.0:OPEN'")
    ap.add_argument("--line-limit", type=int, default=80, help="N-1/N-2 监视阈值%%（默认 80）")
    ap.add_argument("--yes", action="store_true", help="确认正式写入（不加则仅预演）")
    ap.add_argument("--force", action="store_true", help="跳过环境检查（仅用于离线副本测试）")
    args = ap.parse_args()
    return run_jobs(args.db, case=args.case, lf_job=args.lf_job, duration=args.duration,
                    fault_line=args.fault_line, fault_pct=args.fault_pct, faults=args.faults,
                    line_limit=args.line_limit, write=args.yes, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
