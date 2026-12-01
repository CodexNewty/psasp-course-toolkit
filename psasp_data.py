#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
PSASP7 元件数据批量编辑工具（cdb_* 表直读直写）

支持的元件表
------------
    acline   交流线    cdb_acline   1285 字节/条
    load     负荷      cdb_load     757 字节/条

数据机制
--------
PSASP7 把工程数据存成 MySQL 5.0 的 MyISAM 表：
    <PSASP7>\.program\<工程>\db\cdb_xxx.frm / .MYD / .MYI
由本机服务 mysql_psasp（端口 3308）以"符号库"方式挂载，库名见 <工程>.psasp。
每条记录是定长二进制：1 字节记录头 + 定长字段区，数值为 little-endian float64。

本工具只覆盖数值字段，不动 ID_Name / Node_Name 等索引列，
记录长度不变，因此 .MYI 索引始终有效。

用法
----
    python psasp_data.py tables
    python psasp_data.py load list
    python psasp_data.py load export 负荷参数.csv --cn
    python psasp_data.py load apply  负荷修改.csv          # 预演
    python psasp_data.py load apply  负荷修改.csv --yes    # 写入
    python psasp_data.py load set LD2 P=1.488 Q=0.155 --yes
    python psasp_data.py acline list
    python psasp_data.py load restore backups/xxx
"""

import argparse
import csv
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

HDR_LEN = 1                     # MyISAM 定长表记录头

# 运行时发现的环境信息（换台电脑时全部自动探测，也可用命令行参数覆盖）
CFG = {
    "install": None,     # PSASP 安装目录
    "mysql":   None,     # MySQL 安装目录
    "datadir": None,     # MySQL 数据目录（里面有 *.sym）
    "port":    3308,
    "service": "mysql_psasp",
}

# --------------------------------------------------------------------------
# 环境发现：注册表 → MYSQL_INSTALL_DIR.TXT → *.sym
# 这样换电脑、换盘符、改安装目录都不用改代码
# --------------------------------------------------------------------------
def _reg_get(hive, path, name):
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(hive, path) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except OSError:
        return None


def _has_marker(d):
    """PSASP 安装目录的判据：里面有 MYSQL_INSTALL_DIR.TXT。"""
    try:
        return bool(d) and (Path(d) / "MYSQL_INSTALL_DIR.TXT").exists()
    except OSError:
        return False


CONFIG_NAME = "psasp_config.json"


def config_path():
    """配置文件放在 exe 旁边，跟着工具走；换机器时连配置文件一起拷即可。"""
    return app_dir() / CONFIG_NAME


def load_config():
    p = config_path()
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_config(patch):
    p = config_path()
    cfg = load_config()
    for k, v in patch.items():
        if v not in (None, ""):
            cfg[k] = v
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _reg_file_assoc():
    """文件关联里通常写着 "D:////...////PSASP.exe" "%1"，这是安装器必写的线索。"""
    try:
        import winreg
    except ImportError:
        return None
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in (r"SOFTWARE\Classes\psaspfile\shell\open\command",
                    r"SOFTWARE\Classes\PSASP\shell\open\command"):
            v = _reg_get(hive, key, "")
            if not v:
                continue
            m = re.search(r'"([^"]+\.exe)"', str(v), re.I) or \
                re.search(r'([A-Za-z]:\\[^\s"]+\.exe)', str(v), re.I)
            if m and _has_marker(Path(m.group(1)).parent):
                return Path(m.group(1)).parent
    return None


def _reg_install_dir():
    try:
        import winreg
    except ImportError:
        return None
    keys = (r"SOFTWARE\WOW6432Node\PSASP", r"SOFTWARE\PSASP",
            r"SOFTWARE\WOW6432Node\PSASP7", r"SOFTWARE\PSASP7")
    for p in keys:
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for name in ("Install_Dir", "InstallDir", "Path", "InstallPath"):
                v = _reg_get(hive, p, name)
                if v and _has_marker(v):
                    return Path(v)
    return _reg_file_assoc()


def find_install_dir():
    """PSASP 安装目录：命令行/环境变量 → 配置文件 → 注册表 → 常见路径。"""
    bad = []
    env = os.environ.get("PSASP_HOME")
    if env:
        if _has_marker(env):
            CFG["home_src"] = "环境变量 PSASP_HOME"
            CFG["home_bad"] = bad or None
            return Path(env)
        bad.append("PSASP_HOME=%s 里没有 MYSQL_INSTALL_DIR.TXT" % env)

    cfg_home = load_config().get("home")
    if cfg_home:
        if _has_marker(cfg_home):
            CFG["home_src"] = "配置文件 %s" % config_path().name
            CFG["home_bad"] = bad or None
            return Path(cfg_home)
        bad.append("配置文件里的 home=%s 无效" % cfg_home)

    CFG["home_bad"] = bad or None
    reg = _reg_install_dir()
    if reg:
        CFG["home_src"] = "注册表"
        return reg

    for drive in "CDEFGH":
        for sub in (r"Program Files (x86)\PSASP7", r"Program Files\PSASP7",
                    "PSASP7", "PSASP",
                    r"Program Files (x86)\PSASP", r"Program Files\PSASP"):
            r = Path("%s:////%s" % (drive, sub))
            if _has_marker(r):
                CFG["home_src"] = "常见路径"
                return r
    CFG["home_src"] = None
    return None


def read_mysql_conf(install):
    """安装目录下的 MYSQL_INSTALL_DIR.TXT → MySQL 目录与端口。"""
    mysql, port = None, None
    f = Path(install) / "MYSQL_INSTALL_DIR.TXT" if install else None
    if f and f.exists():
        for line in f.read_bytes().decode("gbk", "replace").splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip().lower(), v.strip().strip('"').strip("'").rstrip("\\/")
            if k == "path":
                mysql = Path(v)
            elif k == "port":
                try:
                    port = int(v)
                except ValueError:
                    pass
    return mysql, port


def find_datadir(mysql_dir):
    """MySQL 数据目录：my.ini 的 datadir 优先，否则 <mysql>\\data。"""
    if not mysql_dir:
        return None
    for ini in (Path(mysql_dir) / "my.ini", Path(mysql_dir) / "my.cnf"):
        if ini.exists():
            for line in ini.read_bytes().decode("gbk", "replace").splitlines():
                s = line.strip()
                if s.lower().startswith("datadir") and "=" in s:
                    d = s.split("=", 1)[1].strip().strip('"')
                    if Path(d).is_dir():
                        return Path(d)
    d = Path(mysql_dir) / "data"
    return d if d.is_dir() else None


def find_service(mysql_dir):
    """按 ImagePath 找 mysqld 对应的服务名（仅精确匹配完整 mysql_dir，不猜测无关 MySQL 服务）。"""
    import winreg
    if not mysql_dir:
        return None
    md = str(mysql_dir).lower().rstrip("\\/") + "\\"
    base = r"SYSTEM\CurrentControlSet\Services"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            n = winreg.QueryInfoKey(root)[0]
            names = [winreg.EnumKey(root, i) for i in range(n)]
    except OSError:
        return None
    hits = []
    for name in names:
        img = str(_reg_get(winreg.HKEY_LOCAL_MACHINE, base + "\\" + name, "ImagePath") or "").lower()
        if "mysqld" not in img:
            continue
        if md in img:
            hits.append(name)
    return hits[0] if len(hits) == 1 else None


def is_project_dir(d):
    """工作库判据：至少有一张"正式" cdb_*.MYD（排除 PSASP 自己的 *bak 临时表）。"""
    try:
        for f in Path(d).glob("cdb_*.MYD"):
            if "bak" not in f.name.lower():
                return True
    except OSError:
        pass
    return False


def real_mtime(d):
    """工程最近改动时间，只看正式表（bak 表每次保存都会刷新，会干扰判断）。"""
    ts = [f.stat().st_mtime for f in Path(d).glob("cdb_*.MYD")
          if "bak" not in f.name.lower()]
    return max(ts) if ts else 0


def sym_projects(datadir):
    """MySQL 数据目录里的 *.sym 存的就是工程 db 目录的绝对路径。"""
    out = []
    if not datadir or not Path(datadir).is_dir():
        return out
    for f in Path(datadir).glob("*.sym"):
        try:
            p = Path(f.read_text(encoding="utf-8", errors="ignore").strip())
        except OSError:
            continue
        if p.is_dir() and is_project_dir(p):
            out.append((f.name, p))
    return out


def recent_projects(install):
    """安装目录的 RecentSLGPro.txt 记着最近打开的 .psasp 工程（绝对路径）。"""
    out = []
    if not install:
        return out
    f = Path(install) / "RecentSLGPro.txt"
    if not f.exists():
        return out
    for line in f.read_bytes().decode("gbk", "replace").splitlines():
        s = line.strip().strip('"')
        if not s:
            continue
        base = Path(s)
        if base.suffix.lower() == ".psasp":
            base = base.parent
        for nm in ("db", "DB", "Db"):
            d = base / nm
            if d.is_dir() and is_project_dir(d):
                out.append((base.name, d))
                break
    return out


def all_projects():
    """能定位到的全部工程：上次手选的 → .sym → RecentSLGPro.txt。"""
    discover()
    seen, out = set(), []
    last = load_config().get("last_db")
    if last:
        lp = Path(last)
        if lp.is_dir() and is_project_dir(lp):
            seen.add(str(lp).lower())
            out.append(("上次选择", lp))
    for label, p in sym_projects(CFG["datadir"]):
        k = str(p).lower()
        if k not in seen:
            seen.add(k)
            out.append((label, p))
    for label, p in recent_projects(CFG["install"]):
        k = str(p).lower()
        if k not in seen:
            seen.add(k)
            out.append((label, p))
    return out


def discover(verbose=False):
    """把安装目录/MySQL/端口/服务名/工程库都探出来，填进 CFG（优先级：命令行 > 环境变量 > 配置文件 > 自动探测）。"""
    cfg_file = load_config()
    install = find_install_dir()
    CFG["install"] = install
    mysql, port = read_mysql_conf(install) if install else (None, None)
    if mysql and mysql.is_dir():
        CFG["mysql"] = mysql
    elif mysql:
        CFG["mysql"] = mysql          # 目录不存在也记下来，报告里能看出问题
    if not os.environ.get("PSASP_PORT"):
        if cfg_file.get("port"):
            try:
                CFG["port"] = int(cfg_file["port"])
            except (ValueError, TypeError):
                pass
        elif port:
            CFG["port"] = port
    CFG["datadir"] = find_datadir(CFG["mysql"])
    if not os.environ.get("PSASP_SERVICE"):
        if cfg_file.get("service"):
            CFG["service"] = str(cfg_file["service"])
        else:
            svc = find_service(CFG["mysql"])
            if svc:
                CFG["service"] = svc
    if verbose:
        print("PSASP 安装目录 : %s" % (install or "未找到"))
        if install and CFG.get("home_src"):
            print("                 来自%s" % CFG["home_src"])
        if CFG.get("home_bad"):
            print("  [!] %s（已跳过，改用下面的来源）" % "；".join(CFG["home_bad"]))
        print("MySQL 目录     : %s" % (CFG["mysql"] or "未找到"))
        print("MySQL 数据目录 : %s" % (CFG["datadir"] or "未找到"))
        print("MySQL 端口     : %d" % CFG["port"])
        print("MySQL 服务名   : %s" % CFG["service"])
        syms = sym_projects(CFG["datadir"])
        if syms:
            print("已挂载的工程库 :")
            for name, p in syms:
                print("    %-24s %s" % (name, p))
        else:
            rec = recent_projects(install)
            if rec:
                print("已挂载的工程库 : （没有 .sym，以下来自 RecentSLGPro.txt）")
                for name, p in rec:
                    print("    %-24s %s" % (name, p))
            else:
                print("已挂载的工程库 : （没有 .sym，可能软件没开过）")
    return CFG


# --------------------------------------------------------------------------
# 表定义（字段名, 类型, 字节数, 小数位）—— 与 PSASP 自己的 CREATE TABLE 一致
# 偏移量由长度累加得出，并已用实际字节校验
# --------------------------------------------------------------------------
def _acline_fields():
    s = [
        ("ID",       "int", 4,   0), ("GrpName",  "str", 128, 0),
        ("ID_Name",  "str", 128, 0), ("PhyPos",   "int", 4,   0),
        ("Valid",    "int", 4,   0), ("I_Name",   "str", 128, 0),
        ("J_Name",   "str", 128, 0), ("ID_No",    "int", 4,   0),
        ("I_Break",  "int", 4,   0), ("J_Break",  "int", 4,   0),
        ("Unit",     "int", 4,   0),
        ("R1",       "dbl", 8,   6), ("X1",       "dbl", 8,   6),
        ("B1_Half",  "dbl", 8,   6), ("R0",       "dbl", 8,   6),
        ("X0",       "dbl", 8,   6), ("B0_Half",  "dbl", 8,   6),
        ("Owner",    "int", 4,   0),
        ("Rate_Ka",  "dbl", 8,   5), ("Up_Limit", "dbl", 8,   2),
    ]
    for i in range(1, 6):
        sfx = "" if i == 1 else "_%d" % i
        s += [("Length_Km" + sfx, "dbl", 8, 3), ("Type" + sfx, "str", 20, 0),
              ("R1_Ohm" + sfx, "dbl", 8, 6), ("X1_Ohm" + sfx, "dbl", 8, 6),
              ("B1_Siem" + sfx, "dbl", 8, 3), ("R0_Ohm" + sfx, "dbl", 8, 6),
              ("X0_Ohm" + sfx, "dbl", 8, 5), ("B0_Siem" + sfx, "dbl", 8, 3)]
    s += [("Mode_Ctrl", "int", 4, 0), ("Par_No", "int", 4, 0),
          ("Name_Ctrl", "str", 128, 0), ("Type_Ctrl", "int", 4, 0),
          ("Value_Ctrl", "dbl", 8, 4),
          ("Phypno", "int", 4, 0), ("Phypno_2", "int", 4, 0),
          ("Phypno_3", "int", 4, 0), ("Phypno_4", "int", 4, 0),
          ("Phypno_5", "int", 4, 0), ("DispName", "str", 128, 0)]
    return s


def _load_fields():
    return [
        ("ID",         "int", 4,   0), ("GrpName",   "str", 128, 0),
        ("ID_Name",    "str", 128, 0), ("PhyPos",    "int", 4,   0),
        ("Valid",      "int", 4,   0), ("Node_Name", "str", 128, 0),
        ("No_Load",    "int", 4,   0), ("Mode_Ctrl", "int", 4,   0),
        ("Unit",       "int", 4,   0),
        ("Pl",         "dbl", 8,   6), ("Ql",        "dbl", 8,   6),
        ("V0",         "dbl", 8,   6), ("Angle",     "dbl", 8,   6),
        ("Qmax",       "dbl", 8,   4), ("Qmin",      "dbl", 8,   4),
        ("Pmax",       "dbl", 8,   4), ("Pmin",      "dbl", 8,   4),
        ("Par_Group",  "int", 4,   0), ("Name_Ctrl", "str", 128, 0),
        ("Type_Ctrl",  "int", 4,   0), ("Value_Ctrl", "dbl", 8,  4),
        ("Load_Model", "int", 4,   0), ("Load_Par",  "int", 4,   0),
        ("Z_Percent",  "int", 4,   0), ("DispName",  "str", 128, 0),
    ]


def _generat_fields():
    return [
        ("ID",         "int", 4,   0), ("GrpName",    "str", 128, 0),
        ("ID_Name",    "str", 128, 0), ("PhyPos",     "int", 4,   0),
        ("Valid",      "int", 4,   0), ("Node_Name",  "str", 128, 0),
        ("Mode_Ctrl",  "int", 4,   0), ("Unit",       "int", 4,   0),
        ("Pg",         "dbl", 8,   6), ("Qg",         "dbl", 8,   6),
        ("V0",         "dbl", 8,   6), ("Angle",      "dbl", 8,   6),
        ("Qmax",       "dbl", 8,   6), ("Qmin",       "dbl", 8,   6),
        ("Pmax",       "dbl", 8,   6), ("Pmin",       "dbl", 8,   6),
        ("Par_Group",  "int", 4,   0), ("Name_Ctrl",  "str", 128, 0),
        ("Type_Ctrl",  "int", 4,   0), ("Value_Ctrl", "dbl", 8,   4),
        ("Gen_Model",  "int", 4,   0), ("Gen_Par",    "int", 4,   0),
        ("AVR_Model",  "int", 4,   0), ("AVR_Par",    "int", 4,   0),
        ("GOV_Model",  "int", 4,   0), ("GOV_Par",    "int", 4,   0),
        ("PSS_Model",  "int", 4,   0), ("PSS_Par",    "int", 4,   0),
        ("Rate_MVA",   "dbl", 8,   4), ("Rate_MW",    "dbl", 8,   4),
        ("Xdp",        "dbl", 8,   6), ("Xdpp",       "dbl", 8,   6),
        ("X2",         "dbl", 8,   6), ("Tj",         "dbl", 8,   6),
        ("DispName",   "str", 128, 0),
    ]


def _t2w_fields():
    f = [
        ("ID",       "int", 4,   0), ("GrpName",  "str", 128, 0),
        ("ID_Name",  "str", 128, 0), ("PhyPos",   "int", 4,   0),
        ("Valid",    "int", 4,   0), ("I_Name",   "str", 128, 0),
        ("J_Name",   "str", 128, 0), ("ID_No",    "int", 4,   0),
        ("I_Conn",   "str", 2,   0), ("J_Conn",   "str", 2,   0),
        ("Unit",     "int", 4,   0),
        ("R1",       "dbl", 8,   6), ("X1",       "dbl", 8,   6),
        ("Gm",       "dbl", 8,   6), ("Bm",       "dbl", 8,   6),
        ("Tk",       "dbl", 8,   6), ("Rate_MVA", "dbl", 8,   3),
        ("Up_Limit", "dbl", 8,   2),
        ("Mode_Ctrl", "int", 4,  0), ("Par_No",   "int", 4,   0),
        ("Name_Ctrl", "str", 128, 0), ("Type_Ctrl", "int", 4,  0),
        ("Value_Ctrl", "dbl", 8,  4),
        ("Dps_KW",   "dbl", 8,   3), ("Vs_Perc",  "dbl", 8,   3),
        ("Dp0_KW",   "dbl", 8,   3), ("I0_Perc",  "dbl", 8,   3),
        ("TapMax1",  "int", 4,   0), ("TapMin1",  "int", 4,   0),
        ("P0_Tap1",  "int", 4,   0), ("Vstep_Tap1", "dbl", 8, 2),
        ("V0_Tap1",  "dbl", 8,   4), ("Vpos_Tap1", "int", 4,  0),
        ("TapMax2",  "int", 4,   0), ("TapMin2",  "int", 4,   0),
        ("P0_Tap2",  "int", 4,   0), ("Vstep_Tap2", "dbl", 8, 2),
        ("V0_Tap2",  "dbl", 8,   4), ("Vpos_Tap2", "int", 4,  0),
        ("Zero_Conn", "str", 2,  0),
        ("R0",       "dbl", 8,   6), ("X0",       "dbl", 8,   6),
        ("Phypno",   "int", 4,   0), ("DispName", "str", 128, 0),
        ("Rz0I",     "dbl", 8,   6), ("Xz0I",     "dbl", 8,   6),
        ("Rz0J",     "dbl", 8,   6), ("Xz0J",     "dbl", 8,   6),
        ("Rz0Iohm",  "dbl", 8,   6), ("Xz0Iohm",  "dbl", 8,   6),
        ("Rz0Johm",  "dbl", 8,   6), ("Xz0Johm",  "dbl", 8,   6),
        ("Gm0",      "dbl", 8,   6), ("Bm0",      "dbl", 8,   6),
    ]
    return f


def _bus_fields():
    return [
        ("ID",        "int", 4,   0), ("Bus_Name", "str", 128, 0),
        ("PhyPos",    "int", 4,   0), ("Zone_No",  "int", 4,   0),
        ("PS_Name",   "str", 128, 0), ("Base_kV",  "dbl", 8,   4),
        ("Vmax_kV",   "dbl", 8,   4), ("Vmin_kV",  "dbl", 8,   4),
        ("SC1_MVA",   "dbl", 8,   6), ("SC3_MVA",  "dbl", 8,   6),
        ("HasNode",   "int", 4,   0), ("BusType",  "int", 4,   0),
        ("DispName",  "str", 128, 0),
    ]


TABLES = {
    "acline": {
        "cn": "交流线", "file": "cdb_acline", "fields": _acline_fields(),
        "rec_len": 1285,
        "key": ["ID_Name", "GrpName"],
        "view": ["ID_Name", "GrpName", "I_Name", "J_Name", "Unit", "Owner",
                 "R1", "X1", "B1_Half", "R0", "X0", "B0_Half",
                 "Rate_Ka", "Up_Limit", "Length_Km", "Type", "Valid",
                 "I_Break", "J_Break"],
        "write": ["Unit", "Owner", "R1", "X1", "B1_Half", "R0", "X0", "B0_Half",
                  "Rate_Ka", "Up_Limit", "Length_Km", "Type", "Valid",
                  "I_Break", "J_Break"],
        "alias": {"I侧开关": "I_Break", "J侧开关": "J_Break"},
        "labels": {"ID_Name": "名称", "GrpName": "数据组", "I_Name": "I侧节点",
                   "J_Name": "J侧节点", "Unit": "单位", "Owner": "所属区域",
                   "R1": "R1", "X1": "X1", "B1_Half": "B1/2", "R0": "R0",
                   "X0": "X0", "B0_Half": "B0/2", "Rate_Ka": "额定容量kA",
                   "Up_Limit": "上限%", "Length_Km": "长度km", "Type": "类型",
                   "Valid": "有效", "I_Break": "I侧开关", "J_Break": "J侧开关"},
    },
    "load": {
        "cn": "负荷", "file": "cdb_load", "fields": _load_fields(),
        "rec_len": 757,
        "key": ["ID_Name", "GrpName"],
        "view": ["ID_Name", "GrpName", "Node_Name", "No_Load", "Unit",
                 "Pl", "Ql", "V0", "Angle", "Qmax", "Qmin", "Pmax", "Pmin", "Valid"],
        "write": ["Unit", "Pl", "Ql", "V0", "Angle", "Qmax", "Qmin",
                  "Pmax", "Pmin", "Valid"],
        "alias": {"P": "Pl", "Q": "Ql", "负荷": "Pl", "无功": "Ql",
                  "V": "V0", "电压": "V0", "相角": "Angle"},
        "labels": {"ID_Name": "负荷名称", "GrpName": "数据组",
                   "Node_Name": "负荷节点名", "No_Load": "负荷编号",
                   "Unit": "单位标记", "Pl": "P", "Ql": "Q",
                   "V0": "电压幅值", "Angle": "电压相角",
                   "Qmax": "Qmax", "Qmin": "Qmin", "Pmax": "Pmax",
                   "Pmin": "Pmin", "Valid": "有效标记"},
    },
    "generat": {
        "cn": "发电机", "file": "cdb_generat", "fields": _generat_fields(),
        "rec_len": 821,
        "key": ["ID_Name", "GrpName"],
        "view": ["ID_Name", "GrpName", "Node_Name", "Mode_Ctrl", "Unit",
                 "Pg", "Qg", "V0", "Angle", "Qmax", "Qmin", "Pmax", "Pmin", "Valid",
                 "Gen_Model", "Xdp", "Xdpp", "X2", "Tj", "Rate_MVA", "Rate_MW"],
        "write": ["Valid", "Mode_Ctrl", "Unit", "Pg", "Qg", "V0", "Angle",
                  "Qmax", "Qmin", "Pmax", "Pmin",
                  "Gen_Model", "Gen_Par", "AVR_Model", "AVR_Par",
                  "GOV_Model", "GOV_Par", "PSS_Model", "PSS_Par",
                  "Rate_MVA", "Rate_MW", "Xdp", "Xdpp", "X2", "Tj"],
        "alias": {"P": "Pg", "Q": "Qg", "电压": "V0", "相角": "Angle",
                  "Sn": "Rate_MVA", "Pn": "Rate_MW", "模型": "Gen_Model",
                  "节点类型": "Mode_Ctrl", "机组": "ID_Name", "名称": "ID_Name",
                  "Xd'": "Xdp", "Xd''": "Xdpp", "RateMVA": "Rate_MVA"},
        "enums": {"Mode_Ctrl": {"Slack": 0, "PQ": 1, "PV": -1,
                                "PV-PQ": -2, "PQ-PV": -3}},
        "labels": {"ID_Name": "发电机名称", "GrpName": "数据组",
                   "Node_Name": "节点名", "Mode_Ctrl": "节点类型",
                   "Unit": "单位", "Pg": "P", "Qg": "Q",
                   "V0": "电压幅值", "Angle": "电压相角",
                   "Qmax": "Qmax", "Qmin": "Qmin", "Pmax": "Pmax", "Pmin": "Pmin",
                   "Valid": "有效", "Gen_Model": "同步机模型",
                   "Xdp": "Xd'", "Xdpp": "Xd''", "X2": "X2", "Tj": "Tj",
                   "Rate_MVA": "额定容量MVA", "Rate_MW": "额定功率MW"},
    },
    "t2w": {
        "cn": "双绕组变压器", "file": "cdb_trans_2w", "fields": _t2w_fields(),
        "rec_len": 1067,
        "key": ["ID_Name", "GrpName"],
        "view": ["ID_Name", "GrpName", "I_Name", "J_Name", "Valid",
                 "I_Conn", "J_Conn", "Unit", "R1", "X1", "Gm", "Bm", "Tk",
                 "Rate_MVA", "Up_Limit", "Zero_Conn", "R0", "X0", "Gm0", "Bm0"],
        "write": ["Valid", "I_Conn", "J_Conn", "Unit", "R1", "X1", "Gm", "Bm",
                  "Tk", "Rate_MVA", "Up_Limit", "Zero_Conn", "R0", "X0", "Gm0", "Bm0"],
        "alias": {"变比": "Tk", "变比Tk": "Tk", "接线I": "I_Conn", "接线J": "J_Conn",
                  "零序": "Zero_Conn", "零序接线": "Zero_Conn", "变压器": "ID_Name",
                  "名称": "ID_Name"},
        "labels": {"ID_Name": "变压器名称", "GrpName": "数据组",
                   "I_Name": "I侧节点", "J_Name": "J侧节点", "Valid": "有效",
                   "I_Conn": "I侧接线", "J_Conn": "J侧接线", "Unit": "单位",
                   "R1": "R1", "X1": "X1", "Gm": "Gm", "Bm": "Bm", "Tk": "变比Tk",
                   "Rate_MVA": "额定容量MVA", "Up_Limit": "上限%",
                   "Zero_Conn": "零序接线", "R0": "R0", "X0": "X0",
                   "Gm0": "Gm0", "Bm0": "Bm0"},
    },
    "bus": {
        "cn": "母线", "file": "cdb_bus", "fields": _bus_fields(),
        "rec_len": 445,
        "key": ["Bus_Name"],
        "view": ["Bus_Name", "Zone_No", "PS_Name", "Base_kV", "Vmax_kV", "Vmin_kV",
                 "BusType", "SC1_MVA", "SC3_MVA", "HasNode"],
        "write": ["Zone_No", "Base_kV", "Vmax_kV", "Vmin_kV", "BusType",
                  "SC1_MVA", "SC3_MVA"],
        "alias": {"基准电压": "Base_kV", "电压上限": "Vmax_kV",
                  "电压下限": "Vmin_kV", "分区": "Zone_No", "分区号": "Zone_No",
                  "母线": "Bus_Name", "名称": "Bus_Name"},
        "labels": {"Bus_Name": "母线名", "Zone_No": "分区号", "PS_Name": "厂站名",
                   "Base_kV": "基准电压kV", "Vmax_kV": "电压上限kV",
                   "Vmin_kV": "电压下限kV", "BusType": "母线类型",
                   "SC1_MVA": "短路容量1MVA", "SC3_MVA": "短路容量3MVA",
                   "HasNode": "有节点"},
    },
}


# --------------------------------------------------------------------------
# 由表定义计算字段偏移
# --------------------------------------------------------------------------
class Table:
    def __init__(self, name):
        spec = TABLES[name]
        self.name = name
        self.spec = spec
        self.fields = {}
        off = HDR_LEN
        for n, k, sz, d in spec["fields"]:
            self.fields[n] = {"off": off, "kind": k, "size": sz, "dec": d}
            off += sz
        self.rec_len = off
        exp = spec.get("rec_len")
        if exp is not None and exp != self.rec_len:
            raise SystemExit(
                "表 %s 结构对不上：按本机字段定义算出 %d 字节，工程里是 %d 字节。\n"
                "多半是 PSASP 版本不同（字段增减）。请把 `python psasp_data.py env` 的输出发我，\n"
                "我按新版本重新校准偏移。" % (name, self.rec_len, exp))
        self.enums = spec.get("enums", {})
        self.key = spec["key"]
        self.view = spec["view"]
        self.write = spec["write"]
        self.alias = {**spec["alias"], **{c: c for c in spec["view"]}}
        self.labels = spec["labels"]

    # ---- 编解码 ----
    def pack(self, field, value):
        f = self.fields[field]
        if f["kind"] == "int":
            return struct.pack("<i", int(round(float(value or 0))))
        if f["kind"] == "dbl":
            return struct.pack("<d", round_half_up(float(value or 0), f["dec"]))
        raw = ("" if value is None else str(value)).encode("gbk", "replace")[: f["size"]]
        return raw.ljust(f["size"], b" ")

    def unpack(self, field, buf):
        f = self.fields[field]
        if f["kind"] == "int":
            return struct.unpack("<i", buf)[0]
        if f["kind"] == "dbl":
            return struct.unpack("<d", buf)[0]
        return buf.rstrip(b"\x00 ").decode("gbk", "replace")

    def fmt(self, field, value):
        f = self.fields[field]
        return ("%." + str(f["dec"]) + "f") % value if f["kind"] == "dbl" else str(value)

    def read(self, db_dir):
        path = Path(db_dir) / (self.spec["file"] + ".MYD")
        if not path.exists():
            die("这个工程里没有「%s」表：%s\n"
                "    （不同工程的元件类型不一样，属于正常情况）" % (self.spec["cn"], path.name))
        raw = path.read_bytes()
        self.len_bad = len(raw) % self.rec_len      # 非 0 说明表结构与本工具不一致
        if self.len_bad:
            warn("文件 %d 字节不是记录长度 %d 的整数倍，尾部 %d 字节被忽略（表结构可能变了）"
                 % (len(raw), self.rec_len, self.len_bad))
        recs = []
        for i in range(len(raw) // self.rec_len):
            base = i * self.rec_len
            if raw[base] == 0:                    # 记录头 0 = 已删除
                continue
            rec = {"__base__": base}
            for n, f in self.fields.items():
                a = base + f["off"]
                rec[n] = self.unpack(n, raw[a:a + f["size"]])
            recs.append(rec)
        return recs, raw


def round_half_up(x, dec):
    """MySQL 是四舍五入（远离零），Python 的 round 是银行家舍入，这里对齐 MySQL。"""
    q = Decimal(1).scaleb(-dec)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


# --------------------------------------------------------------------------
# 环境 / 输出
# --------------------------------------------------------------------------
def warn(msg):
    print("[!] " + msg, file=sys.stderr)


def die(msg, code=1):
    print("[x] " + msg, file=sys.stderr)
    sys.exit(code)


class WriteAbort(Exception):
    """写盘或重建索引失败时抛出，由事务块统一回滚后再终止。"""


def psasp_running():
    """检测 PSASP.exe 是否在运行。返回 True / False / None(检测失败，调用方应按阻止处理)。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq PSASP.exe"],
                           capture_output=True, timeout=15)
        if r.returncode != 0:
            return None
        return b"psasp.exe" in (r.stdout or b"").lower()
    except Exception:
        return None


def db_port_open(timeout=0.6):
    """探测 3308 是否在监听。

    返回 True / False / None(不确定)。
    注意：Windows 上端口没人监听时，有的环境回 RST（立刻 ConnectionRefused），
    有的环境被防火墙静默丢包，只会超时 —— 后者不能当成"开着"，也不能当成"关着"，
    所以返回 None，由调用方改用文件占用情况来判断。
    """
    try:
        with socket.create_connection(("127.0.0.1", CFG["port"]), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def dir_writable(d):
    """数据目录能不能写 —— 区分"没权限"和"被 mysqld 占用"两种情况。"""
    probe = Path(d) / ".__psasp_probe__"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def service_start(timeout=20):
    """把 MySQL 服务拉起来并等到端口可连。
    注意：PSASP 自己也会尝试启动服务，但它不会重连 —— 所以必须由我们把服务先起好。"""
    if db_port_open() is True:
        return True
    subprocess.run(["net", "start", CFG["service"]], capture_output=True)
    waited = 0.0
    while waited < timeout:
        if db_port_open() is True:
            return True
        time.sleep(0.5)
        waited += 0.5
    return False


def file_locked(path):
    """能不能以读写方式独占打开 —— 被 mysqld 占着时会 PermissionError。"""
    try:
        with open(path, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return True


def find_db_dir(explicit=None, for_write=False):
    """定位工程库目录。优先级：--db > 环境变量 > 注册的 .sym > 安装目录扫描。"""
    if explicit:
        p = Path(explicit)
        if not is_project_dir(p):
            baks = list(p.glob("cdb_*bak.MYD")) if p.is_dir() else []
            if baks:
                die("这个目录里只有 PSASP 的临时备份表（%d 张 cdb_*bak），不是工程库：\n"
                    "    %s\n"
                    "    工程库应有 cdb_bus.MYD / cdb_acline.MYD 这类正式表。" % (len(baks), p))
            die("这个目录下没有 cdb_*.MYD：%s" % p)
        return p
    env = os.environ.get("PSASP_DB")
    if env and Path(env).is_dir():
        return Path(env)

    discover()
    projs = sym_projects(CFG["datadir"])
    if not projs:                       # 没有 .sym 时退回"最近打开的工程"
        projs = recent_projects(CFG["install"])
    if len(projs) > 1:
        listing = "\n".join("    %-24s %s" % (n, p) for n, p in projs)
        if for_write:
            die("检测到 %d 个已打开的工程，写入必须用 --db 指明是哪一个：\n%s\n"
                "    例：--db \"%s\"" % (len(projs), listing, projs[0][1]))
        warn("检测到 %d 个已打开的工程，下面选的是最近改动的那个（要指定请加 --db）："
             % len(projs))
        for line in listing.splitlines():
            warn(line)
        projs.sort(key=lambda x: real_mtime(x[1]), reverse=True)
        warn("→ 本次使用：%s" % projs[0][1])
    if projs:
        return projs[0][1]

    if CFG["install"]:
        prog = Path(CFG["install"]) / ".program"
        if prog.is_dir():
            cands = []
            for d in sorted(prog.iterdir()):
                for nm in ("db", "DB", "Db"):     # 有人把工程目录建成 DB
                    if (d / nm).is_dir():
                        cands.append(d / nm)
                        break
            if cands:
                return cands[0]
    if not CFG["install"]:
        die("没找到 PSASP 安装目录，所以也找不到工程库。\n"
            "    ① 装在不常见的盘：psasp-data.exe find --save\n"
            '    ② 已知路径：psasp-data.exe config --set-home "E:\\PSASP7"\n'
            '    ③ 只临时用一次：psasp-data.exe --home "E:\\PSASP7" env')
    die("没找到工程数据库。先用软件打开一次工程，或加 --db 指定 <工程>\\db 目录。\n"
        "    诊断：psasp-data.exe env")


def project_info(db_dir):
    proj = Path(db_dir).parent
    info = {}
    pf = proj / (proj.name + ".psasp")
    if pf.exists():
        for line in pf.read_bytes().decode("gbk", "replace").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                info[k.strip()] = v.strip()
    return proj, info


def app_dir():
    """脚本所在目录；打包成 exe 后取 exe 所在目录（不能用 __file__，那是临时解压目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def backup(db_dir, table, tag):
    root = app_dir() / "backups"
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    d = root / ("%s_%s" % (tag, stamp))
    n = 1
    while d.exists():                      # 同一秒内多次备份也不能撞名
        n += 1
        d = root / ("%s_%s_%d" % (tag, stamp, n))
    d.mkdir(parents=True)
    for ext in (".frm", ".MYD", ".MYI"):
        src = Path(db_dir) / (table.spec["file"] + ext)
        if src.exists():
            shutil.copy2(src, d / src.name)
    return d


def table_out(rows, cols):
    if not rows:
        print("（无数据）")
        return
    w = {c: max(len(str(c)), max(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print("  ".join(str(c).ljust(w[c]) for c in cols))
    print("  ".join("-" * w[c] for c in cols))
    for r in rows:
        print("  ".join(str(r.get(c, "")).ljust(w[c]) for c in cols))


def guard_write(force, stop_service, db=None, table=None):
    """写盘前的环境检查：软件没关、服务没停、表文件仍被占用，都拒绝写入。"""
    if table is not None and getattr(table, "len_bad", 0) and not force:
        die("「%s」表结构与本工具不一致（文件尾部多出 %d 字节）。\n"
            "    多半是 PSASP 版本不同；这种表写进去会错位，已拒绝。\n"
            "    确认无误想强行写，加 --force。" % (table.spec["cn"], table.len_bad))
    myd = Path(db) / (table.spec["file"] + ".MYD") if (db and table) else None

    def blocked():
        msgs = []
        pr = psasp_running()
        if pr is True:
            msgs.append("PSASP.exe 正在运行")
        elif pr is None:
            msgs.append("无法确认 PSASP.exe 是否在运行（tasklist 超时或失败，安全起见拒绝写入）")
        port = db_port_open()
        if port is True:
            msgs.append("MySQL 服务 %s 正在运行（%d 在监听）" % (CFG["service"], CFG["port"]))
        if db and not dir_writable(db):
            msgs.append("对数据目录没有写权限（需要用管理员身份运行）")
        elif myd is not None and file_locked(myd):
            msgs.append("%s 仍被占用" % myd.name)
        return msgs, port

    problems, port = blocked()
    if not problems:
        return True
    if force:
        warn("跳过环境检查（--force）：" + "；".join(problems))
        return True
    if stop_service:
        pr = psasp_running()
        if pr is True:
            die("PSASP.exe 还开着，先关掉软件再来。")
        if pr is None:
            die("无法确认 PSASP.exe 是否已关闭（tasklist 失败），请确认后重试或加 --force。")
        if port is True or (myd is not None and file_locked(myd)):
            print("[*] 正在停止 MySQL 服务 %s ..." % CFG["service"])
            subprocess.run(["net", "stop", CFG["service"]], capture_output=True)
            time.sleep(1.0)
            problems, _ = blocked()
            if not problems:
                print("[*] 服务已停止。")
                return True
        else:
            return True
        die("停止失败，请用管理员终端执行：net stop %s" % CFG["service"])
    die("拒绝写入：" + "；".join(problems) + "\n"
        "    为什么必须停：直接改 cdb_*.MYD 时，mysqld 的索引缓存会和磁盘对不上；\n"
        "    改名还要用 myisamchk 重建 .MYI，那个工具要求独占文件。\n"
        "    只读操作（list / export / 预演）不受影响，软件开着也能用。\n"
        "    写入请：关闭 PSASP → 管理员终端 net stop %s → 重跑本命令\n"
        "    （或加 --stop-service 让脚本自己停服务）。" % CFG["service"])


# --------------------------------------------------------------------------
# 子命令
# --------------------------------------------------------------------------
def cmd_tables(args):
    print("%-10s %-8s %-12s %s" % ("表名", "元件", "数据文件", "记录长度"))
    print("-" * 52)
    for k, v in TABLES.items():
        t = Table(k)
        print("%-10s %-8s %-12s %d 字节" % (k, v["cn"], v["file"], t.rec_len))


def cmd_config(args):
    """查看/保存持久配置（写在 exe 旁边，换机器可连配置一起拷）。"""
    # 注意：不能复用全局 --home 的 dest，否则子命令的 None 会覆盖全局值
    patch = {"home": getattr(args, "cfg_home", None),
             "port": getattr(args, "cfg_port", None),
             "service": getattr(args, "cfg_service", None)}
    if any(v not in (None, "") for v in patch.values()):
        f = save_config(patch)
        print("[√] 已保存到 %s" % f)
        if patch.get("home") and not _has_marker(patch["home"]):
            warn("这个目录里没有 MYSQL_INSTALL_DIR.TXT，可能不是 PSASP 安装目录：%s"
                 % patch["home"])
        print()
    f = config_path()
    print("配置文件       : %s%s" % (f, "" if f.exists() else "（还没创建）"))
    cfg = load_config()
    for k in ("home", "port", "service"):
        if cfg.get(k):
            print("  %-8s %s" % (k, cfg[k]))
    print()
    discover(verbose=True)


def cmd_find(args):
    """全盘搜 PSASP 安装目录（认 MYSQL_INSTALL_DIR.TXT），找到后可一键保存。"""
    depth = getattr(args, "max_depth", 4) or 4
    roots = [Path("%s://" % d) for d in "CDEFGHIJ" if Path("%s://" % d).exists()]
    if not roots:
        die("没有可扫描的磁盘")
    skip = {"windows", "$recycle.bin", "system volume information", "programdata",
            "temp", "tmp", "appdata", "recovery", "node_modules", ".git",
            "程序文件", "文档", "documents"}
    print("扫描 %s（最多 %d 层）..." % ("、".join(str(r) for r in roots), depth))
    found = []
    for root in roots:
        base = len(root.parts)
        for cur, dirs, files in os.walk(root):
            p = Path(cur)
            dirs[:] = [d for d in dirs
                       if d.lower() not in skip and not d.startswith("$")]
            if "MYSQL_INSTALL_DIR.TXT" in files:
                found.append(p)
                dirs[:] = []
                continue
            if len(p.parts) - base >= depth:
                dirs[:] = []
        if len(found) >= 10:
            break
    if not found:
        die("没找到 PSASP 安装目录。\n"
            "    确认装的是 PSASP 7.x —— 6.x 用文本文件存数据，没有 MySQL 也没有这个文件。")
    print("\n找到 %d 个候选：" % len(found))
    for i, p in enumerate(found, 1):
        print("  %d) %s" % (i, p))
    if getattr(args, "save", False):
        f = save_config({"home": str(found[0])})
        print("\n[√] 已把第 1 个写入 %s" % f)
    else:
        print('\n保存下来：psasp-data.exe config --set-home "%s"' % found[0])


def cmd_env(args):
    """换电脑时先跑这个：看脚本到底认到了哪些路径。"""
    discover(verbose=True)
    try:
        db = find_db_dir(args.db)
        proj, info = project_info(db)
        print("工程目录       : %s" % proj)
        print("工程数据目录   : %s" % db)
        print("MySQL 库名     : %s" % info.get("slg", "（未知）"))
        n = 0
        for k in TABLES:
            t = Table(k)
            if (Path(db) / (t.spec["file"] + ".MYD")).exists():
                recs, _ = t.read(db)
                n += 1
                print("    %-8s %-10s %d 条 / 记录 %d 字节" % (k, TABLES[k]["cn"], len(recs), t.rec_len))
        if not n:
            warn("数据目录里没有可识别的 cdb_*.MYD")
    except SystemExit:
        print("工程数据目录   : 未定位到（先打开一次 PSASP 工程，或用 --db 指定）")


def cmd_info(args):
    db = find_db_dir(args.db)
    proj, info = project_info(db)
    discover()
    print("PSASP 安装 : %s" % (CFG["install"] or "未找到"))
    print("MySQL 服务 : %s（端口 %d）" % (CFG["service"], CFG["port"]))
    print("工程目录 : %s" % proj)
    print("数据目录 : %s" % db)
    print("MySQL 库 : %s" % info.get("slg", "（未知）"))
    port = db_port_open()
    print("服务状态 : %s" % ("运行中（端口 %d 已监听，表文件被占用）" % CFG["port"] if port is True else
                             "已停止（可安全写文件）" if port is False else
                             "端口探测超时，按文件占用情况判断"))
    print("PSASP    : %s" % ("运行中" if psasp_running() else "未运行"))
    print()
    for k in TABLES:
        t = Table(k)
        try:
            recs, raw = t.read(db)
            print("%-8s %-10s 记录 %d 字节 × %d 条" % (k, TABLES[k]["cn"], t.rec_len, len(recs)))
        except FileNotFoundError:
            print("%-8s %-10s （文件不存在）" % (k, TABLES[k]["cn"]))


def cmd_list(args, t):
    db = find_db_dir(args.db)
    recs, _ = t.read(db)
    rows = [{c: (t.fmt(c, r[c]) if t.fields[c]["kind"] == "dbl" else r[c]) for c in t.view}
            for r in recs]
    table_out(rows, t.view)
    print("\n共 %d 条%s" % (len(rows), TABLES[t.name]["cn"]))


def cmd_verify(args, t):
    db = find_db_dir(args.db)
    recs, raw = t.read(db)
    print("%s：%d 字节，%d 条有效记录，记录长度 %d。"
          % (t.spec["file"], len(raw), len(recs), t.rec_len))
    bad = 0
    for r in recs:
        bad_flag = []
        if not r[t.key[0]]:
            bad_flag.append("名称为空")
        for c in t.view:
            if t.fields[c]["kind"] == "dbl":
                v = r[c]
                if v != v or abs(v) > 1e9:
                    bad_flag.append("%s=%r" % (c, v))
        if bad_flag:
            bad += 1
            warn("%s：%s" % (r[t.key[0]], "，".join(bad_flag)))
    print("校验%s。" % ("通过" if not bad else "发现 %d 条异常" % bad))


def cmd_export(args, t):
    db = find_db_dir(args.db)
    recs, _ = t.read(db)
    header = [t.labels.get(c, c) if args.cn else c for c in t.view]
    with open(args.csv, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in recs:
            w.writerow([t.fmt(c, r[c]) if t.fields[c]["kind"] == "dbl" else r[c] for c in t.view])
    print("已导出 %d 条%s → %s" % (len(recs), TABLES[t.name]["cn"], args.csv))


def load_csv(path, t):
    rev = {v: k for k, v in t.labels.items()}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rd = csv.reader(fh)
        try:
            header = next(rd)
        except StopIteration:
            die("CSV 是空的：%s" % path)
        cols = []
        for h in header:
            h = h.strip()
            h = t.alias.get(h, rev.get(h, h))
            cols.append(h)
        if t.key[0] not in cols:
            die("CSV 缺少『%s / %s』列，无法定位记录" % (t.labels.get(t.key[0]), t.key[0]))
        rows = []
        for ln, cells in enumerate(rd, start=2):
            if not any(c.strip() for c in cells):
                continue
            row = {c: (cells[i].strip() if i < len(cells) else "")
                   for i, c in enumerate(cols) if c}
            row["__line__"] = ln
            rows.append(row)
    return rows


def diff(recs, rows, t):
    idx = {tuple(r[k] for k in t.key): r for r in recs}
    changes, errors = [], []
    for row in rows:
        key = tuple((row.get(k) or ("BASIC" if k == "GrpName" else "")) for k in t.key)
        if key not in idx:
            errors.append("第 %s 行：库里没有这条记录（%s）" % (row.get("__line__"), " / ".join(key)))
            continue
        rec = idx[key]
        for col in t.write:
            if row.get(col) in (None, ""):     # 注意：0 / 0.0 是有效值，不能当空跳过
                continue
            f = t.fields[col]
            val = row[col]
            if col in t.enums and str(val).strip() in t.enums[col]:
                val = str(t.enums[col][str(val).strip()])
            try:
                if f["kind"] == "dbl":
                    new = round_half_up(float(val), f["dec"])
                    same = abs(new - round_half_up(rec[col], f["dec"])) < 10 ** (-(f["dec"] + 2))
                elif f["kind"] == "int":
                    new = int(float(val)); same = new == int(rec[col])
                else:
                    new = str(val); same = new == str(rec[col])
            except ValueError:
                errors.append("第 %s 行 %s：'%s' 不是数值" % (row.get("__line__"), col, row[col]))
                continue
            if not same:
                changes.append({"key": key, "rec": rec, "field": col, "new": new,
                                "old_s": t.fmt(col, rec[col]), "new_s": t.fmt(col, new)})
    return changes, errors


def write_changes(db, t, changes):
    raw = bytearray((Path(db) / (t.spec["file"] + ".MYD")).read_bytes())
    for ch in changes:
        f = t.fields[ch["field"]]
        a = ch["rec"]["__base__"] + f["off"]
        raw[a:a + f["size"]] = t.pack(ch["field"], ch["new"])
    tmp = Path(db) / (t.spec["file"] + ".MYD.new")
    tmp.write_bytes(raw)
    try:
        os.replace(tmp, Path(db) / (t.spec["file"] + ".MYD"))
    except PermissionError:
        tmp.unlink(missing_ok=True)
        die("%s.MYD 正被占用（MySQL 没停干净），已放弃写入，原文件未改动。" % t.spec["file"])


def do_apply(db, t, changes, args):
    print("待修改 %d 处（涉及 %d 条记录）：\n"
          % (len(changes), len({c["key"] for c in changes})))
    table_out([{"记录": "/".join(c["key"]), "字段": c["field"],
                "原值": c["old_s"], "新值": c["new_s"]} for c in changes],
              ["记录", "字段", "原值", "新值"])
    if not args.yes:
        print("\n这是预演（dry-run），没有写盘。确认无误后加 --yes 执行。")
        return
    if not guard_write(args.force, args.stop_service, db, t):
        return
    bak = backup(db, t, "before_apply")
    print("\n[*] 已备份到 %s" % bak)
    write_changes(db, t, changes)
    print("[*] 写入完成，回读校验 ...")
    recs2, _ = t.read(db)
    idx = {tuple(r[k] for k in t.key): r for r in recs2}
    bad = 0
    for ch in changes:
        now = idx[ch["key"]][ch["field"]]
        if t.fmt(ch["field"], now) != ch["new_s"]:
            bad += 1
            warn("校验不符：%s %s 期望 %s 实际 %s"
                 % ("/".join(ch["key"]), ch["field"], ch["new_s"], t.fmt(ch["field"], now)))
    if bad:
        die("有 %d 处不符，请 restore %s 回滚。" % (bad, bak))
    print("[√] 全部 %d 处校验通过。" % len(changes))
    if db_port_open() is not True:
        print("\n[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请用管理员终端执行：net start %s" % CFG["service"])
    else:
        print("\n下一步：打开 PSASP 即可看到新数据。")


def cmd_apply(args, t):
    db = find_db_dir(args.db, for_write=True)
    recs, _ = t.read(db)
    rows = load_csv(args.csv, t)
    changes, errors = diff(recs, rows, t)
    for e in errors:
        warn(e)
    if not changes:
        print("没有需要修改的字段。")
        return
    if errors and not args.force:
        die("有 %d 行数据有问题，已中止（确认无误可加 --force 忽略）。" % len(errors))
    do_apply(db, t, changes, args)


def cmd_set(args, t):
    assigns = []
    for item in args.pairs:
        item = item.replace(",", " ")
        for piece in item.split():
            if "=" not in piece:
                die("参数格式应为 字段=值，例如 P=1.488 Q=0.155")
            k, v = piece.split("=", 1)
            k = k.strip()
            k = t.alias.get(k) or {v: n for n, v in t.labels.items()}.get(k) or k
            if k not in t.write:
                die("%s 不能这样改（可改：%s）" % (k, ", ".join(t.write)))
            assigns.append((k, v.strip()))
    db = find_db_dir(args.db, for_write=True)
    recs, _ = t.read(db)
    hit = [r for r in recs if r[t.key[0]] == args.name
           and (not args.group or (len(t.key) > 1 and r[t.key[1]] == args.group))]
    if not hit:
        die("没找到 %s" % args.name)
    if len(hit) > 1:
        die("%s 在多个数据组里都有，请加 --group" % args.name)
    rec = hit[0]
    row = {k: rec[k] for k in t.key}
    row["__line__"] = "-"
    row.update(dict(assigns))
    changes, errors = diff([rec], [row], t)
    for e in errors:
        warn(e)
    if not changes:
        print("值没有变化。")
        return
    do_apply(db, t, changes, args)


NODE_FILE = "cdb_node"
NODE_REC = 537
NODE_BUS_OFF = 5
NODE_NAME_OFF = 133


def read_nodes(db):
    """读 cdb_node：返回 [{'__base__','ID','Bus_Name','Node_Name','PS_Name'}]。"""
    path = Path(db) / (NODE_FILE + ".MYD")
    if not path.exists():
        return []
    raw = path.read_bytes()
    if len(raw) % NODE_REC != 0:
        die("cdb_node.MYD 字节长度(%d)不是预期记录长度(%d)的整数倍，版本可能不匹配，已拒绝操作。"
            % (len(raw), NODE_REC))
    out = []
    for i in range(len(raw) // NODE_REC):
        b = i * NODE_REC
        if raw[b] == 0:
            continue
        f_bus = raw[b + NODE_BUS_OFF:b + NODE_BUS_OFF + 128]
        f_node = raw[b + NODE_NAME_OFF:b + NODE_NAME_OFF + 128]
        out.append({
            "__base__": b,
            "nul": (b"\x00" in f_bus) or (b"\x00" in f_node),
            "ID": struct.unpack("<i", raw[b + 1:b + 5])[0],
            "Bus_Name": raw[b + NODE_BUS_OFF:b + NODE_BUS_OFF + 128].rstrip(b"\x00 ").decode("gbk", "replace"),
            "Node_Name": raw[b + NODE_NAME_OFF:b + NODE_NAME_OFF + 128].rstrip(b"\x00 ").decode("gbk", "replace"),
            "PS_Name": raw[b + 277:b + 405].rstrip(b"\x00 ").decode("gbk", "replace"),
        })
    return out


def _put_name(buf, off, name):
    """CHAR(128) 必须用空格补齐 —— 用 \\x00 补齐会让软件按名字匹配不上。"""
    raw = name.encode("gbk")[:127]
    buf[off:off + 128] = raw.ljust(128, b" ")


def patch_node_names(db, mapping):
    """把节点表里等于旧名的 Bus_Name / Node_Name 一起换掉，返回替换条数。"""
    path = Path(db) / (NODE_FILE + ".MYD")
    if not path.exists() or not mapping:
        return 0
    buf = bytearray(path.read_bytes())
    hit = 0
    for i in range(len(buf) // NODE_REC):
        b = i * NODE_REC
        if buf[b] == 0:
            continue
        changed = False
        for off in (NODE_BUS_OFF, NODE_NAME_OFF):
            cur = bytes(buf[b + off:b + off + 128]).rstrip(b"\x00 ").decode("gbk", "replace")
            if cur in mapping:
                _put_name(buf, b + off, mapping[cur])
                changed = True
        if changed:
            hit += 1
    if hit:
        tmp = path.with_suffix(".MYD.new")
        tmp.write_bytes(buf)
        os.replace(tmp, path)
    return hit


def _myisamchk():
    """定位 myisamchk.exe（--db 直接指定目录时也要能探测到环境）。"""
    if not CFG["mysql"]:
        discover()
    if CFG["mysql"]:
        cand = Path(CFG["mysql"]) / "bin" / "myisamchk.exe"
        if cand.exists():
            return cand
    hit = shutil.which("myisamchk")
    return Path(hit) if hit else None


def _rebuild_index_file(db, base_name, exe):
    """按文件基名重建 .MYI（服务必须是停的）。失败抛 WriteAbort 以便事务块统一回滚。"""
    base = str(Path(db) / base_name)
    r = subprocess.run([str(exe), "-r", "-q", base], capture_output=True)
    if r.returncode != 0:
        raise WriteAbort("重建索引失败：\n%s" % (r.stdout + r.stderr).decode("gbk", "replace")[:800])
    chk = subprocess.run([str(exe), "-c", base], capture_output=True)
    if chk.returncode != 0:
        raise WriteAbort("索引检查未通过：\n%s" % (chk.stdout + chk.stderr).decode("gbk", "replace")[:800])
    return exe


def _rebuild_index(db, t, exe):
    return _rebuild_index_file(db, t.spec["file"], exe)


def _load_mapping(args):
    """命令行或 CSV → [(旧名, 新名)]。"""
    if getattr(args, "map", None):
        path = Path(args.map)
        if not path.exists():
            die("找不到映射文件：%s" % path)
        pairs = []
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 2:
                    continue
                a, b = row[0].strip(), row[1].strip()
                if not a or not b or a in ("旧名", "原名", "old"):
                    continue
                pairs.append((a, b))
        if not pairs:
            die("映射文件里没有有效行（两列：旧名,新名）")
        return pairs
    if not args.old or not args.new:
        die("两种写法：`rename 旧名 新名`，或 `rename --map 映射.csv`")
    return [(args.old.strip(), args.new.strip())]


def cmd_rename(args, t):
    """给母线改名：支持批量；有元件引用会拒绝；已上图需显式 --with-slg。"""
    db = find_db_dir(args.db, for_write=True)
    recs, _ = t.read(db)
    names = {r["Bus_Name"] for r in recs}
    pairs = _load_mapping(args)

    seen = set()
    for old, new in pairs:
        if old not in names:
            die("没有这条母线：%s" % old)
        if new in names:
            die("母线 %s 已经存在，改名会撞主键（Bus_Name 是主键）" % new)
        if new in seen:
            die("新名字重复：%s" % new)
        if len(new.encode("gbk")) > 127:
            die("新名字不能为空，且不超过 127 字节（GBK）")
        seen.add(new)
    olds = [o for o, _ in pairs]
    if len(set(olds)) != len(olds):
        die("同一行旧名字出现了多次")

    users = []
    for tname, fields in (("acline", ("I_Name", "J_Name")),
                          ("t2w", ("I_Name", "J_Name")),
                          ("generat", ("Node_Name",)),
                          ("load", ("Node_Name",))):
        tt = Table(tname)
        if not (Path(db) / (tt.spec["file"] + ".MYD")).exists():
            continue
        rs, _ = tt.read(db)
        for r in rs:
            for f in fields:
                if r.get(f) in olds:
                    users.append("%s %s（%s）" % (TABLES[tname]["cn"], r[tt.key[0]], f))
    if users:
        die("还有元件连着这些母线，改名单靠数据库会断网：\n    %s\n"
            "    请在软件里改名（软件会级联更新线路/变压器/发电机/负荷）。"
            % "\n    ".join(users[:15]))

    slg_dir = Path(db).parent / "slg"
    bus_id = {r["Bus_Name"]: r["ID"] for r in recs}
    slg_map = load_slg_map(db)
    plan, total = {}, 0

    if slg_map is not None:
        # 按"母线类型 + 数据库主键"精确定位，不会误伤别类图元
        for old, new in pairs:
            rid = bus_id[old]
            pos = []
            for f, els in slg_map.items():
                for e in els:
                    if e["type"] == "bus" and e["db_id"] == rid:
                        for off, ln in slg_name_slots(e):
                            pos.append((f, off, ln))
            plan[old] = (new, pos)
            total += len(pos)
        if total and not getattr(args, "with_slg", False):
            die("这些母线已经画在单线图上（共 %d 处名字）：\n    %s\n"
                "    只改数据库会让图和数据对不上。加 --with-slg 一起改（可精确定位，"
                "不会误伤其它元件），或在软件里改名。"
                % (total, "\n    ".join(o for o, (_, h) in plan.items() if h)))
    else:
        die("单线图结构无法识别（PSASP 版本可能不同），无法精确定位这条母线的图元。\n"
            "    为避免把别的元件标签改坏，已中止。两条路：\n"
            "      ① 在软件里改名（软件会级联更新图）；\n"
            "      ② 换一台同版本的机器再跑。")

    print("改名计划：")
    for old, new in pairs:
        extra = "，图上 %d 处" % len(plan[old][1]) if old in plan else ""
        print("    %-12s → %-12s%s" % (old, new, extra))
    if not args.yes:
        print("\n这是预演，没有写盘。确认后加 --yes。")
        return
    if not guard_write(args.force, args.stop_service, db, t):
        return
    exe = _myisamchk()
    if exe is None:
        die("找不到 myisamchk.exe，无法重建索引（改名会动主键）。")

    bak = backup(db, t, "before_rename")
    for ext in (".frm", ".MYD", ".MYI"):
        nsrc = Path(db) / (NODE_FILE + ext)
        if nsrc.exists():
            shutil.copy2(nsrc, bak / nsrc.name)
    for f in {f for _, (_, h) in plan.items() for f, _, _ in h}:
        shutil.copy2(f, bak / f.name)
    print("[*] 已备份到 %s（含 cdb_node 与 SLG）" % bak)

    try:
        path = Path(db) / "cdb_bus.MYD"
        raw = bytearray(path.read_bytes())
        idx = {r["Bus_Name"]: r for r in recs}
        for old, new in pairs:
            off = idx[old]["__base__"] + t.fields["Bus_Name"]["off"]
            raw[off:off + 128] = t.pack("Bus_Name", new)
        tmp = path.with_suffix(".MYD.new")
        tmp.write_bytes(raw)
        os.replace(tmp, path)

        n_node = patch_node_names(db, dict(pairs))
        if n_node:
            print("[*] 节点表 cdb_node 同步改名 %d 条" % n_node)

        print("[*] 正在重建索引（myisamchk）...")
        _rebuild_index(db, t, exe)
        if n_node:
            _rebuild_index_file(db, NODE_FILE, exe)

        for old, (new, hits) in plan.items():
            nb = new.encode("gbk")
            by_file = {}
            for f, pos, span in hits:
                by_file.setdefault(f, []).append((pos, span))
            for f, items in by_file.items():
                data = bytearray(f.read_bytes())
                for pos, span in items:
                    data[pos:pos + span] = nb.ljust(span, b"\x00")
                    if span == SLG_GNAME_LEN:
                        _set_label_width(data, pos, new)
                f.write_bytes(data)
                print("[*] 已更新图元名：%s（%d 处）" % (f.name, len(items)))
    except BaseException as e:
        warn("出错，正在回滚：%s" % e)
        for base_nm in (t.spec["file"], NODE_FILE):
            for ext in (".frm", ".MYD", ".MYI"):
                src = bak / (base_nm + ext)
                if src.exists():
                    shutil.copy2(src, Path(db) / src.name)
        for f in {f for _, (_, h) in plan.items() for f, _, _ in h}:
            src = bak / f.name
            if src.exists():
                shutil.copy2(src, f)
        if isinstance(e, SystemExit):
            raise
        die("已回滚到备份 %s" % bak)

    recs2, _ = t.read(db)
    by_id2 = {r["ID"]: r["Bus_Name"] for r in recs2}
    bad2 = [(o, n, by_id2.get(bus_id[o])) for o, n in pairs
            if by_id2.get(bus_id[o]) != n]
    if bad2:
        die("改名后校验不符（按记录 ID 比对）：%s；请 restore %s"
            % ("；".join("%s→%s 实际 %s" % b for b in bad2[:5]), bak))
    for old, (new, positions) in plan.items():
        nb = new.encode("gbk")
        for f, pos, span in positions:
            if not f.read_bytes()[pos:pos + span].startswith(nb):
                die("图里 %s 的这处名字没改成 %s，请 restore %s" % (f.name, new, bak))
    print("[√] 改名完成，共 %d 条母线。" % len(recs2))
    if plan:
        print("    图上共更新 %d 处，请打开软件确认图形正常。" % total)
    if db_port_open() is not True:
        print("[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请用管理员终端执行：net start %s" % CFG["service"])


def cmd_sync_node(args, t):
    """把 cdb_node 里的 Bus_Name / Node_Name 按 ID 对齐到 cdb_bus。"""
    db = find_db_dir(args.db, for_write=True)
    buses, _ = t.read(db)
    by_id = {r["ID"]: r["Bus_Name"] for r in buses}
    nodes = read_nodes(db)
    if not nodes:
        die("这个工程没有节点表 cdb_node。")

    plan = []
    for n in nodes:
        new = by_id.get(n["ID"])
        if not new:
            continue
        if n["Bus_Name"] == new and n["Node_Name"] == new and not n.get("nul"):
            continue
        if n["Bus_Name"] != n["Node_Name"]:
            warn("ID=%d 的节点名(%s)和母线名(%s)本来就不一样，跳过" %
                 (n["ID"], n["Node_Name"], n["Bus_Name"]))
            continue
        plan.append((n, new))

    if not plan:
        print("节点表和母线表已经一致，不需要修。")
        return
    print("将要修正 %d 条节点记录：" % len(plan))
    table_out([{"ID": n["ID"], "节点表里的名字": n["Bus_Name"], "母线表里的名字": new,
                "问题": "填充是0" if n.get("nul") else "名字不一致"}
               for n, new in plan], ["ID", "节点表里的名字", "母线表里的名字", "问题"])
    if not args.yes:
        print("\n这是预演，没有写盘。确认后加 --yes。")
        return
    if not guard_write(args.force, args.stop_service, db, t):
        return
    exe = _myisamchk()
    if exe is None:
        die("找不到 myisamchk.exe，无法重建索引。")
    bak = backup(db, t, "before_syncnode")
    for ext in (".frm", ".MYD", ".MYI"):
        nsrc = Path(db) / (NODE_FILE + ext)
        if nsrc.exists():
            shutil.copy2(nsrc, bak / nsrc.name)
    print("[*] 已备份 cdb_node 到 %s" % bak)

    mapping = {n["Bus_Name"]: new for n, new in plan}
    try:
        hit = patch_node_names(db, mapping)
        print("[*] 已修正 %d 条，正在重建节点表索引 ..." % hit)
        _rebuild_index_file(db, NODE_FILE, exe)
    except BaseException as e:
        warn("出错，正在回滚 cdb_node：%s" % e)
        for ext in (".frm", ".MYD", ".MYI"):
            src = bak / (NODE_FILE + ext)
            if src.exists():
                shutil.copy2(src, Path(db) / src.name)
        if isinstance(e, SystemExit):
            raise
        die("已回滚 cdb_node 到备份 %s" % bak)

    left = [n for n in read_nodes(db)
            if by_id.get(n["ID"]) and n["Bus_Name"] != by_id[n["ID"]]]
    if left:
        die("还有 %d 条没对齐，请 restore %s" % (len(left), bak))
    print("[√] 节点表已和母线表对齐。")
    if db_port_open() is not True:
        print("[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请执行：net start %s" % CFG["service"])


def _bus_num(name):
    """从母线名尾部取编号：Bus12 → 12，母线3 → 3。"""
    m = re.search(r"(\d+)\s*$", name or "")
    return int(m.group(1)) if m else None


def _bus_num_strict(name):
    """只认已规范化的 Bus<数字>；Bus1*3 这类复制体返回 None（不能猜 * 后面的号）。"""
    m = re.fullmatch(r"Bus(\d+)", (name or "").strip())
    return int(m.group(1)) if m else None


def bus_names_ready(db):
    """母线名是否已统一成 Bus1..BusN；返回 (ok, 不合规的名字列表)。"""
    path = Path(db) / (TABLES["bus"]["file"] + ".MYD")
    if not path.exists():
        return True, []
    try:
        recs, _ = Table("bus").read(db)
    except SystemExit:
        return False, ["（母线表读取失败）"]
    bad = [r["Bus_Name"] for r in recs if _bus_num_strict(r["Bus_Name"]) is None]
    return (not bad), bad


def patch_field_names(db, t, mapping, field="ID_Name"):
    """按名字映射改某张表的一个字符串字段（空格补齐，符合 MySQL CHAR 规则）。"""
    path = Path(db) / (t.spec["file"] + ".MYD")
    buf = bytearray(path.read_bytes())
    f = t.fields[field]
    hit = 0
    for i in range(len(buf) // t.rec_len):
        b = i * t.rec_len
        if buf[b] == 0:
            continue
        cur = bytes(buf[b + f["off"]:b + f["off"] + f["size"]]).rstrip(b"\x00 ").decode("gbk", "replace")
        if cur in mapping:
            raw = mapping[cur].encode("gbk")[:f["size"]]
            buf[b + f["off"]:b + f["off"] + f["size"]] = raw.ljust(f["size"], b" ")
            hit += 1
    tmp = path.with_suffix(".MYD.new")
    tmp.write_bytes(buf)
    os.replace(tmp, path)
    return hit


def write_fields(db, t, items):
    """items = [(rec, {字段: 新值}), ...]，按记录偏移写字段。"""
    path = Path(db) / (t.spec["file"] + ".MYD")
    buf = bytearray(path.read_bytes())
    for rec, vals in items:
        for k, v in vals.items():
            f = t.fields[k]
            a = rec["__base__"] + f["off"]
            buf[a:a + f["size"]] = t.pack(k, v)
    tmp = path.with_suffix(".MYD.new")
    tmp.write_bytes(buf)
    os.replace(tmp, path)


def plan_acline_names(lines, normalize=False):
    """按无序母线对分组 → L{小}{大}_{序号}。

    normalize=True（要求母线名已是 Bus1..BusN）：
      * 组内按 (ID_No, ID_Name) 排序，保住现有 _1/_2 的身份；
      * 额外给出 new_idno = 0/1…，rev 表示需要交换 I/J；
      * 排序按母线号，不看字符串。
    """
    num = _bus_num_strict if normalize else _bus_num
    groups = {}
    for r in lines:
        ni, nj = num(r["I_Name"]), num(r["J_Name"])
        if ni is None or nj is None:
            continue
        key = (min(ni, nj), max(ni, nj))
        groups.setdefault(key, []).append(r)
    plan, notes = [], []
    for key in sorted(groups):
        rs = groups[key]
        if normalize:
            rs.sort(key=lambda r: (r["ID_No"], r["ID_Name"]))
        else:
            rs.sort(key=lambda r: (0 if num(r["I_Name"]) < num(r["J_Name"]) else 1,
                                   r["ID_Name"]))
        for k, r in enumerate(rs, 1):
            rev = num(r["I_Name"]) > num(r["J_Name"])
            new = "L%d%d_%d" % (key[0], key[1], k)
            item = {"rec": r, "old": r["ID_Name"], "new": new,
                    "conn": "%s-%s" % (r["I_Name"], r["J_Name"]), "rev": rev}
            if normalize:
                item["new_idno"] = k - 1
                if rev:
                    notes.append("[方向] %s：%s→%s 翻转为 %s→%s"
                                 % (new, r["I_Name"], r["J_Name"], r["J_Name"], r["I_Name"]))
                if r["ID_No"] != k - 1:
                    notes.append("[回路号] %s：ID_No %s → %d"
                                 % (new, r["ID_No"], k - 1))
            elif rev:
                notes.append("[提示] %s 方向为 %s→%s（与 L%d%d_1 相反），不影响计算，"
                             "但潮流报表符号相反；暂稳故障请选 L%d%d_1"
                             % (new, r["I_Name"], r["J_Name"], key[0], key[1], key[0], key[1]))
            plan.append(item)
    return plan, notes


def plan_t2w_names(ts, kv):
    """按低压母线号排 T1..Tn；判断 I 侧是否为低压侧。"""
    items = []
    for r in ts:
        i, j = r["I_Name"], r["J_Name"]
        kvi, kvj = kv.get(i), kv.get(j)
        if kvi is None or kvj is None:
            continue
        if kvi < kvj:
            lv, hv = i, j
        elif kvj < kvi:
            lv, hv = j, i
        else:
            lv, hv = (i, j) if (_bus_num(i) or 0) > (_bus_num(j) or 0) else (j, i)
        items.append({"rec": r, "lv": lv, "hv": hv,
                      "reversed": r["I_Name"] != lv})
    items.sort(key=lambda x: _bus_num(x["lv"]) or 0)
    for k, it in enumerate(items, 1):
        it["old"] = it["rec"]["ID_Name"]
        it["new"] = "T%d" % k
        it["conn"] = "%s-%s" % (it["rec"]["I_Name"], it["rec"]["J_Name"])
        it["rev"] = it["reversed"]
    return items, []


def plan_generat_names(recs, by_bus=False, slack_bus=None):
    """平衡机排 G0，其余按母线号顺序排 G1..Gn（与 T1/T2/T3 一一对应）。"""
    from collections import Counter
    items = []
    for r in recs:
        n = _bus_num(r["Node_Name"])
        items.append({"rec": r, "node": r["Node_Name"], "num": n or 0,
                      "old": r["ID_Name"], "conn": r["Node_Name"], "rev": False,
                      "slack": (r.get("Mode_Ctrl") == 0) or
                               (bool(slack_bus) and r["Node_Name"] == slack_bus)})
    notes = []
    if by_bus:
        cnt = Counter(it["num"] for it in items)
        seen = Counter()
        for it in items:
            seen[it["num"]] += 1
            base = "G%d" % it["num"]
            it["new"] = base if cnt[it["num"]] == 1 else "%s_%d" % (base, seen[it["num"]])
        return items, notes

    slack = [it for it in items if it["slack"]]
    rest = [it for it in items if not it["slack"]]
    order = []
    if slack:
        slack.sort(key=lambda x: x["num"])
        slack[0]["new"] = "G0"
        order.append(slack[0])
        rest.extend(slack[1:])
    else:
        notes.append("[提示] 没有找到 Slack 机（节点类型=0），本次不生成 G0。"
                     "把平衡机设成 Slack 后重跑，或加 --slack-bus Bus1 指定。")
    rest.sort(key=lambda x: x["num"])
    for k, it in enumerate(rest, 1):
        it["new"] = "G%d" % k
    order.extend(rest)
    return order, notes


def plan_unit_names(recs, prefix, use_seq=False):
    """发电机/负荷：按所接母线编号命名（G7 / LD2）；同母线多台加 _1 _2。"""
    from collections import Counter
    items = []
    for r in recs:
        n = _bus_num(r["Node_Name"])
        if n is None:
            continue
        items.append({"rec": r, "node": r["Node_Name"], "num": n,
                      "old": r["ID_Name"], "conn": r["Node_Name"], "rev": False})
    items.sort(key=lambda x: x["num"])
    if use_seq:
        for k, it in enumerate(items, 1):
            it["new"] = "%s%d" % (prefix, k)
        return items, []
    cnt = Counter(it["num"] for it in items)
    seen = Counter()
    for it in items:
        seen[it["num"]] += 1
        base = "%s%d" % (prefix, it["num"])
        it["new"] = base if cnt[it["num"]] == 1 else "%s_%d" % (base, seen[it["num"]])
    return items, []


def _flip_t2w(rec):
    """把变压器两端对调：接线互换、零序 IG↔JG、变比取倒数(0保持0)、中性点阻抗与分接头 I↔J。"""
    return {
        "I_Name": rec["J_Name"], "J_Name": rec["I_Name"],
        "I_Conn": rec["J_Conn"], "J_Conn": rec["I_Conn"],
        "Zero_Conn": {"IG": "JG", "JG": "IG"}.get(rec["Zero_Conn"], rec["Zero_Conn"]),
        "Tk": (1.0 / rec["Tk"]) if rec["Tk"] else 0.0,
        "Rz0I": rec["Rz0J"], "Xz0I": rec["Xz0J"],
        "Rz0J": rec["Rz0I"], "Xz0J": rec["Xz0I"],
        "Rz0Iohm": rec["Rz0Johm"], "Xz0Iohm": rec["Xz0Johm"],
        "Rz0Johm": rec["Rz0Iohm"], "Xz0Johm": rec["Xz0Iohm"],
        "TapMax1": rec.get("TapMax2", 0), "TapMax2": rec.get("TapMax1", 0),
        "TapMin1": rec.get("TapMin2", 0), "TapMin2": rec.get("TapMin1", 0),
        "P0_Tap1": rec.get("P0_Tap2", 0), "P0_Tap2": rec.get("P0_Tap1", 0),
        "Vstep_Tap1": rec.get("Vstep_Tap2", 0.0), "Vstep_Tap2": rec.get("Vstep_Tap1", 0.0),
        "V0_Tap1": rec.get("V0_Tap2", 0.0), "V0_Tap2": rec.get("V0_Tap1", 0.0),
        "Vpos_Tap1": rec.get("Vpos_Tap2", 0), "Vpos_Tap2": rec.get("Vpos_Tap1", 0),
    }


def cmd_direction(args, t):
    """只检查/翻转变压器方向，不动名字（重名也不影响）。"""
    db = find_db_dir(args.db, for_write=True)
    recs, _ = t.read(db)
    buses, _ = Table("bus").read(db)
    kv = {r["Bus_Name"]: r["Base_kV"] for r in buses}
    items, _ = plan_t2w_names(recs, kv)
    if not items:
        die("没有可判断方向的变压器（母线名末尾要带编号）")

    rows = [{"名称": it["old"], "连接": it["conn"], "低压侧": it["lv"],
             "基准电压": "%.1f/%.1f" % (kv.get(it["rec"]["I_Name"], 0), kv.get(it["rec"]["J_Name"], 0)),
             "方向": "反向" if it["rev"] else "正常"} for it in items]
    table_out(rows, ["名称", "连接", "低压侧", "基准电压", "方向"])

    rev = [it for it in items if it["rev"]]
    print()
    if not rev:
        print("全部正常（I 侧都是低压侧）。")
        return
    print("%d 台方向反了：I 侧是高压侧。" % len(rev))
    print("翻转会交换 I/J、I_Conn↔J_Conn、零序 IG↔JG、变比取倒数、中性点阻抗对调。")
    if not args.yes:
        print("\n这是预演，没有写盘。确认后加 --yes 执行翻转。")
        return
    if not guard_write(args.force, args.stop_service, db, t):
        return
    exe = _myisamchk()
    if exe is None:
        die("找不到 myisamchk.exe，无法重建索引。")
    bak = backup(db, t, "before_direction")
    print("[*] 已备份到 %s" % bak)
    try:
        write_fields(db, t, [(it["rec"], _flip_t2w(it["rec"])) for it in rev])
        print("[*] 已翻转 %d 台，正在重建索引 ..." % len(rev))
        _rebuild_index(db, t, exe)
    except BaseException as e:
        warn("出错，正在回滚 %s：%s" % (t.spec["file"], e))
        for ext in (".frm", ".MYD", ".MYI"):
            src = bak / (t.spec["file"] + ext)
            if src.exists():
                shutil.copy2(src, Path(db) / src.name)
        if isinstance(e, SystemExit):
            raise
        die("已回滚到备份 %s" % bak)

    items2, _ = plan_t2w_names(t.read(db)[0], kv)
    left = [it for it in items2 if it["rev"]]
    if left:
        die("还有 %d 台没翻过来，请 restore %s" % (len(left), bak))
    print("[√] 方向已统一：I 侧为低压侧。")
    if db_port_open() is not True:
        print("[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请执行：net start %s" % CFG["service"])


# 单线图定长记录规格：(计数槽位, type_id, 表名, 记录长度, 名字偏移(相对记录头), 第二名字距, 类型字段前缀)
SLG_HEADER = 3746
SLG_COUNTS = 3466
# 名字字段长度：第 1 处（图形标注）只有 64 字节，紧随其后是字号/边距等字段；
# 第 2 处（记录末尾绑定名）128 字节，正好到记录结束。写错会覆盖字号等属性。
SLG_GNAME_LEN = 64
SLG_TNAME_LEN = 128
SLG_SPECS = [
    (0, 1, "bus",    637,  166,  343, 1),
    (1, 2, "generat", 628,  157,  343, 0),
    (2, 3, "load",    850,  157,  565, 0),
    (3, 4, "acline", 1294,  157, 1009, 0),
    (5, 6, "t2w",    1294,  157, 1009, 0),
]


def parse_slg(path):
    """按定长记录解析单线图：返回 [{name,type,db_id,g_pos,t_pos}]；格式不符抛 ValueError。"""
    data = Path(path).read_bytes()
    if not data.startswith(b"psasp70"):
        raise ValueError("不是 PSASP7 的 SLG 文件")
    if len(data) < SLG_HEADER:
        raise ValueError("文件过短")
    counts = struct.unpack_from("<20H", data, SLG_COUNTS)
    pos, out = SLG_HEADER, []
    for slot, tid, tname, rl, goff, delta, pre in SLG_SPECS:
        for _ in range(counts[slot]):
            rec = data[pos:pos + rl]
            if len(rec) < rl:
                raise ValueError("记录越界 @%d" % pos)
            if struct.unpack_from("<I", rec, pre)[0] != tid:
                raise ValueError("类型不符 @%d" % pos)
            if rec[pre + 24:pre + 28] != b"\x01\x01\x01\x00":
                raise ValueError("锚点不符 @%d" % pos)
            g = pos + goff
            t = g + delta
            out.append({"type": tname,
                        "db_id": struct.unpack_from("<I", rec, pre + 32)[0],
                        "g_pos": g, "t_pos": t,
                        "name": data[g:g + 128].split(b"\x00")[0].decode("gbk", "replace")})
            pos += rl
    return out


def _set_label_width(buf, pos, name):
    """第 1 处名字后面 +64/+68 是标签像素宽度（实测 = GBK 字节数 × 6），改名后同步。"""
    try:
        w = len(name.encode("gbk")) * 6
        h = struct.unpack_from("<H", buf, pos + 66)[0]
        struct.pack_into("<4H", buf, pos + 64, w, h, w, h)
    except Exception:
        pass


def slg_name_slots(e):
    """一个图元里两处名字的 (位置, 可写长度)。

    第 1 处（图形标注）只有 64 字节 —— 紧随其后是字号/边距等字段，
    写成 128 会把这些字节清零，图上文字会变小或错位（曾踩过）。
    第 2 处（记录末尾的绑定名）128 字节，正好到记录结束。
    """
    if SLG_GNAME_LEN != 64 or SLG_TNAME_LEN != 128:
        die("SLG 名字字段长度常量被改动（应为 64/128），已中止以免写坏图。")
    return [(e["g_pos"], SLG_GNAME_LEN), (e["t_pos"], SLG_TNAME_LEN)]


def load_slg_map(db):
    """解析工程下所有 slg，返回 {文件名: [元素]}；任一文件解析失败返回 None（回退旧方法）。"""
    slg_dir = Path(db).parent / "slg"
    if not slg_dir.is_dir():
        return {}
    out = {}
    for f in sorted(slg_dir.glob("*.slg")):
        try:
            out[f] = parse_slg(f)
        except (ValueError, struct.error):
            return None
    return out


def cmd_autoname(args, t):
    """交流线按通道自动命名；变压器按低压母线排号并检查方向。"""
    db = find_db_dir(args.db, for_write=True)
    recs, _ = t.read(db)

    normalize = bool(getattr(args, "normalize_direction", False))
    if t.name == "acline":
        if normalize:
            ok, bad = bus_names_ready(db)
            if not ok:
                die("母线名还没统一成 Bus1..BusN（%s…）。\n"
                    "    请先做母线重命名，再统一交流线方向/回路号：\n"
                    "    母线名里带 * 时无法判断编号，这里不猜，避免把 L 名字算错。"
                    % "、".join(bad[:4]))
        plan, notes = plan_acline_names(recs, normalize=normalize)
    elif t.name == "generat":
        plan, notes = plan_generat_names(recs,
                                         by_bus=getattr(args, "bus", False),
                                         slack_bus=getattr(args, "slack_bus", None))
    elif t.name == "load":
        plan, notes = plan_unit_names(recs, "LD", getattr(args, "seq", False))
    elif t.name == "t2w":
        buses, _ = Table("bus").read(db)
        kv = {r["Bus_Name"]: r["Base_kV"] for r in buses}
        plan, notes = plan_t2w_names(recs, kv)
        for it in plan:
            if it["reversed"]:
                notes.append("[注意] %s(%s) 的 I 侧是高压侧 %s，J 侧才是低压 %s"
                             % (it["new"], it["conn"], it["rec"]["I_Name"], it["lv"]))
    else:
        die("autoname 支持 acline / t2w / generat / load")

    if not plan:
        die("没有可自动命名的记录（母线名末尾没有编号？）")

    # 其它元件占用的名字（按表保存，便于判断"图上是否可区分"）
    names_by_table = {}
    for tname in ("bus", "acline", "t2w", "generat", "load"):
        tt = Table(tname)
        if not (Path(db) / (tt.spec["file"] + ".MYD")).exists():
            continue
        try:
            rs, _ = tt.read(db)
        except SystemExit:
            continue
        names_by_table[tname] = {r[tt.key[0]] for r in rs}
    other = set().union(*[v for k, v in names_by_table.items() if k != t.name])

    # 单线图定位：优先按"记录头里的 db_id"硬绑定（type + db_id 唯一），失败才回退到按名字
    slg_map = load_slg_map(db)
    skipped, kept = [], []

    if slg_map is not None:
        for p in plan:
            rid = p["rec"]["ID"]
            pos = []
            for f, els in slg_map.items():
                for e in els:
                    if e["type"] == t.name and e["db_id"] == rid:
                        for off, ln in slg_name_slots(e):
                            pos.append((f, off, ln))
            p["pos"] = pos
            kept.append(p)
        plan = kept
    else:
        # 解析失败 = SLG 不是已知版本。此时不能猜（旧办法靠 g_name-16 的 aa 00 00 00 判图形块，
        # 但那 12 字节是 RGB 颜色，绿色文字的发电机就不是 aa）。
        # 只改库会让图和库脱节，所以只要工程里有单线图就整体中止。
        slg_dir = Path(db).parent / "slg"
        if slg_dir.is_dir() and any(slg_dir.glob("*.slg")):
            die("单线图结构无法识别（PSASP 版本可能不同），改名会让图和库脱节，已中止。\n"
                "    ① 在软件里改名（软件会同时更新图）；\n"
                "    ② 或换一台版本相同的机器。")
        for p in plan:
            p["pos"] = []

    if skipped:
        print("[!] 以下名字已跳过（请在软件里单独改）：")
        for p in skipped:
            print("      %-10s → %-10s（%s）  %s"
                  % (p["old"], p["new"], p["conn"], p.get("why", "图里认不出属于本类")))
    if not plan:
        die("没有可自动命名的记录（全部与其它元件重名）。")

    olds = {p["old"] for p in plan}
    news = [p["new"] for p in plan]
    if len(set(news)) != len(news):
        die("新名字有重复，已中止")
    exist = {r[t.key[0]] for r in recs}
    clash = [n for n in news if n in exist and n not in olds]
    if clash:
        die("这些新名字已经存在，会撞主键：%s" % "、".join(clash))

    if normalize:
        real = [p for p in plan
                if p["old"] != p["new"] or p.get("rev")
                or p["rec"]["ID_No"] != p["new_idno"]]
    else:
        real = [p for p in plan if p["old"] != p["new"]]
    only_flip = (t.name == "t2w" and getattr(args, "fix_direction", False)
                 and any(p.get("rev") for p in plan))
    if not real and not only_flip:
        print("  当前名字/方向/回路号都已符合规则，无需改动。")
        return
    if not real and only_flip:
        print("  名字无需调整，只翻转方向。")
    plan = real or plan

    print("自动命名计划（%d 条）：" % len(plan))
    if normalize:
        rows = [{"原名": p["old"], "新名": p["new"], "连接": p["conn"],
                 "方向": "反向→翻转" if p.get("rev") else "正常",
                 "ID_No": "%s→%d" % (p["rec"]["ID_No"], p["new_idno"]),
                 "图中": "%d 处" % len(p["pos"]) if p["pos"] else "未上图"} for p in plan]
        table_out(rows, ["原名", "新名", "连接", "方向", "ID_No", "图中"])
    else:
        rows = [{"原名": p["old"], "新名": p["new"], "连接": p["conn"],
                 "方向": "反向" if p.get("rev") else "正常",
                 "图中": "%d 处" % len(p["pos"]) if p["pos"] else "未上图"} for p in plan]
        table_out(rows, ["原名", "新名", "连接", "方向", "图中"])
    for n in notes:
        print(n)

    rev_all = [p for p in plan if p.get("rev")]
    if t.name == "t2w" and rev_all:
        print("\n共 %d 台方向反了（I 侧是高压）。加 --fix-direction 会一并翻转：\n"
              "    交换 I/J、I_Conn↔J_Conn、零序 IG↔JG、变比取倒数、中性点阻抗对调。"
              % len(rev_all))

    if not args.yes:
        print("\n这是预演，没有写盘。确认后加 --yes。")
        return
    if not guard_write(args.force, args.stop_service, db, t):
        return
    exe = _myisamchk()
    if exe is None:
        die("找不到 myisamchk.exe，无法重建索引。")

    for p in plan:
        for f, pos, span in p["pos"]:
            if len(p["new"].encode("gbk")) > span:
                die("%s 在图里只有 %d 字节，放不下 %s" % (p["old"], span, p["new"]))

    bak = backup(db, t, "before_autoname")
    touched = {f for p in plan for (f, _pos, _span) in p["pos"]}
    for f in touched:
        shutil.copy2(f, bak / f.name)
    print("[*] 已备份到 %s" % bak)

    try:
        mapping = {p["old"]: p["new"] for p in plan}
        print("[*] 已改名 %d 条" % patch_field_names(db, t, mapping))

        if normalize:
            flips = []
            for p in plan:
                r = p["rec"]
                vals = {}
                if p.get("rev"):
                    vals.update({"I_Name": r["J_Name"], "J_Name": r["I_Name"],
                                 "I_Break": r["J_Break"], "J_Break": r["I_Break"]})
                if r["ID_No"] != p["new_idno"]:
                    vals["ID_No"] = p["new_idno"]
                if vals:
                    flips.append((r, vals))
            if flips:
                write_fields(db, t, flips)
                print("[*] 已统一方向/回路号：%d 条" % len(flips))

        if t.name == "t2w" and getattr(args, "fix_direction", False):
            flips = [(p["rec"], _flip_t2w(p["rec"])) for p in plan if p.get("rev")]
            if flips:
                write_fields(db, t, flips)
                print("[*] 已翻转 %d 台变压器的方向（I/J、接线、零序、变比）" % len(flips))

        print("[*] 正在重建索引（myisamchk）...")
        _rebuild_index(db, t, exe)

        by_file = {}
        for p in plan:
            for f, pos, span in p["pos"]:
                by_file.setdefault(f, []).append((pos, span, p["new"]))
        for f, items in by_file.items():
            data = bytearray(f.read_bytes())
            for pos, span, nm in items:
                data[pos:pos + span] = nm.encode("gbk").ljust(span, b"\x00")
                if span == SLG_GNAME_LEN:
                    _set_label_width(data, pos, nm)
            f.write_bytes(data)
            print("[*] 已更新图元名：%s（%d 处）" % (f.name, len(items)))
    except BaseException as e:
        warn("出错，回滚：%s" % e)
        for ext in (".frm", ".MYD", ".MYI"):
            src = bak / (t.spec["file"] + ext)
            if src.exists():
                shutil.copy2(src, Path(db) / src.name)
        for f in touched:
            src = bak / f.name
            if src.exists():
                shutil.copy2(src, f)
        if isinstance(e, SystemExit):
            raise
        die("已回滚到 %s" % bak)

    recs2, _ = t.read(db)
    by_id = {r["ID"]: r[t.key[0]] for r in recs2}
    bad = [(p["old"], p["new"], by_id.get(p["rec"]["ID"])) for p in plan
           if by_id.get(p["rec"]["ID"]) != p["new"]]
    if bad:
        die("校验不符（按记录 ID 比对）：%s；请 restore %s"
            % ("；".join("%s→%s 实际 %s" % b for b in bad[:5]), bak))

    if normalize:
        byid2 = {r["ID"]: r for r in recs2}
        bad2 = []
        for p in plan:
            r0 = p["rec"]
            r2 = byid2.get(r0["ID"])
            if not r2:
                bad2.append((p["new"], "记录丢失"))
                continue
            exp_i = r0["J_Name"] if p.get("rev") else r0["I_Name"]
            exp_j = r0["I_Name"] if p.get("rev") else r0["J_Name"]
            if (r2["I_Name"], r2["J_Name"], r2["ID_No"]) != (exp_i, exp_j, p["new_idno"]):
                bad2.append((p["new"], "%s→%s ID_No=%s"
                             % (r2["I_Name"], r2["J_Name"], r2["ID_No"])))
        if bad2:
            die("方向/回路号校验不符：%s；请 restore %s"
                % ("；".join("%s %s" % b for b in bad2[:5]), bak))
    print("[√] 自动命名完成，共 %d 条。" % len(plan))
    if db_port_open() is not True:
        print("[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请执行：net start %s" % CFG["service"])


TABLE_ORDER = ["bus", "acline", "t2w", "generat", "load"]


def _map_json_field(tt, f):
    rev = {v: k for k, v in tt.labels.items()}
    return tt.alias.get(f) or rev.get(f) or f


def plan_json_jobs(db, data):
    """把 {名字: {字段: 值}} 按名字分派到各表，返回 (jobs, unknown, ambiguous)。"""
    tables = {}
    for name in TABLE_ORDER:
        tt = Table(name)
        if not (Path(db) / (tt.spec["file"] + ".MYD")).exists():
            continue
        recs, _ = tt.read(db)
        tables[name] = (tt, recs, {r[tt.key[0]]: r for r in recs})

    groups, unknown, ambiguous = {}, [], []
    for key, fields in data.items():
        hits = [tn for tn, (_t, _r, idx) in tables.items() if key in idx]
        if not hits:
            unknown.append(key)
            continue
        if len(hits) > 1 and isinstance(fields, dict):
            cand = [tn for tn in hits
                    if any(_map_json_field(tables[tn][0], str(f)) in tables[tn][0].write
                           for f in fields)]
            if len(cand) == 1:
                hits = cand
        if len(hits) > 1:
            ambiguous.append((key, hits))
            continue
        groups.setdefault(hits[0], []).append(key)

    jobs = []
    for tn, keys in groups.items():
        tt, recs, idx = tables[tn]
        rows = []
        for key in keys:
            rec = idx[key]
            row = {k: rec[k] for k in tt.key}
            row["__line__"] = key
            for f, v in data[key].items():
                row[_map_json_field(tt, str(f))] = v
            rows.append(row)
        changes, errors = diff(recs, rows, tt)
        jobs.append((tt, changes, errors))
    return jobs, unknown, ambiguous


def cmd_jobs(args):
    """一键写入 N-1 / N-2 / 国标三相短路 / 暂态稳定故障作业。"""
    try:
        import psasp_jobs
    except Exception as e:
        die("找不到 psasp_jobs 模块：%s" % e)

    db = find_db_dir(args.db, for_write=True)
    plan = dict(case=args.case, lf_job=args.lf_job, duration=args.duration,
                fault_line=args.fault_line, fault_pct=args.fault_pct,
                faults=args.faults, line_limit=args.line_limit,
                backup_root=str(app_dir() / "backups"),
                myisamchk_exe=_myisamchk(), port=CFG["port"])

    rc = psasp_jobs.run_jobs(db, write=False, **plan)
    if rc:
        die("预演中断（返回码 %d）" % rc)
    if not args.yes:
        print("\n确认后加 --yes 真正写入（必要时再配 --stop-service）。")
        return

    if not guard_write(args.force, args.stop_service, db, Table("bus")):
        return
    print()
    try:
        rc = psasp_jobs.run_jobs(db, write=True, quiet=True, force=args.force, **plan)
        if rc:
            die("写入失败（返回码 %d），请按上面的提示处理。" % rc)
    finally:
        if db_port_open() is not True:
            print("[*] 正在启动数据库服务 ...")
            if service_start():
                print("[√] 服务已启动，可以直接打开 PSASP。")
            else:
                warn("服务没起来，请执行：net start %s" % CFG["service"])


def cmd_import(args):
    """import <file.json>：一个文件可含多张表，按名字自动分派后写入。"""
    path = Path(args.json)
    if not path.exists():
        die("找不到文件：%s" % path)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        die("JSON 解析失败：%s" % e)
    if not isinstance(data, dict) or not data:
        die('JSON 顶层必须是对象，形如 {"L12_1": {"R1": 0.00143}}')
    if any(k in data for k in ("case_id", "corridors", "buses", "line_type")):
        die("这是【方案定义文件】，不是改值文件；需要 {\"元件名\": {\"字段\": 值}}")

    db = find_db_dir(args.db, for_write=True)
    jobs, unknown, ambiguous = plan_json_jobs(db, data)
    if unknown:
        die("这些名字在库里找不到，整批不写：\n    " + "\n    ".join(unknown[:20]))
    if ambiguous:
        die("这些名字在多张表里都有且字段无法区分：\n    "
            + "\n    ".join("%s（%s）" % (k, "/".join(h)) for k, h in ambiguous[:20]))
    err = [(t, e) for t, _c, e in jobs if e]
    if err:
        die("；".join("%s：%s" % (TABLES[t.name]["cn"], e[0]) for t, e in err[:3]))

    jobs = [(t, c) for t, c, _e in jobs if c]
    if not jobs:
        print("所有字段与文件一致，无需修改。")
        return

    total = sum(len(c) for _t, c in jobs)
    print("分派结果：")
    for t, c in jobs:
        print("    %-10s %2d 条记录，%3d 处修改"
              % (TABLES[t.name]["cn"], len({x["key"] for x in c}), len(c)))
    print("\n合计 %d 处。" % total)
    if not args.yes:
        print("\n这是预演，没有写盘。确认后加 --yes。")
        return
    if not guard_write(args.force, args.stop_service, db, jobs[0][0]):
        return

    for t, c in jobs:
        bak = backup(db, t, "before_import_%s" % t.name)
        print("[*] %s：备份 %s" % (TABLES[t.name]["cn"], bak.name))
        write_changes(db, t, c)
        recs2, _ = t.read(db)
        idx = {tuple(r[k] for k in t.key): r for r in recs2}
        wrong = [x for x in c
                 if t.fmt(x["field"], idx[x["key"]][x["field"]]) != x["new_s"]]
        if wrong:
            die("%s 有 %d 处校验不符，请 restore %s"
                % (TABLES[t.name]["cn"], len(wrong), bak))
        print("[√] %s：%d 处写入成功" % (TABLES[t.name]["cn"], len(c)))

    print("\n[√] 合计 %d 处写入并回读校验通过。" % total)
    if db_port_open() is not True:
        print("[*] 正在启动数据库服务 ...")
        if service_start():
            print("[√] 服务已启动，可以直接打开 PSASP。")
        else:
            warn("服务没起来，请执行：net start %s" % CFG["service"])


def cmd_lf_jobs(args):
    """lf-jobs：大方式写入 BASIC → 方案1 + 作业_1(大) + 作业_2(小) 与独立快照。"""
    try:
        import psasp_lf_jobs as lf
    except Exception as e:
        die("缺少 psasp_lf_jobs.py（或导入失败）：%s" % e)

    db = find_db_dir(args.db, for_write=True)
    for p, label in ((args.big, "大方式"), (args.small, "小方式")):
        if p and not Path(p).is_file():
            die("找不到%s JSON：%s" % (label, p))

    jobs = []
    if args.big:
        try:
            data = json.loads(Path(args.big).read_text(encoding="utf-8-sig"))
        except Exception as e:
            die("大方式 JSON 解析失败：%s" % e)
        if not isinstance(data, dict) or not data:
            die('大方式 JSON 顶层必须是对象，形如 {"L12_1": {"R1": 0.00143}}')
        jobs, unknown, ambiguous = plan_json_jobs(db, data)
        if unknown:
            die("这些名字在库里找不到，整批不写：\n    " + "\n    ".join(unknown[:20]))
        if ambiguous:
            die("这些名字在多张表里都有且字段无法区分：\n    "
                + "\n    ".join("%s（%s）" % (k, "/".join(h)) for k, h in ambiguous[:20]))
        err = [(t, e) for t, _c, e in jobs if e]
        if err:
            die("；".join("%s：%s" % (TABLES[t.name]["cn"], e[0]) for t, e in err[:3]))
        jobs = [(t, c) for t, c, _e in jobs if c]
        if jobs:
            print("大方式先写入 BASIC：")
            for t, c in jobs:
                print("    %-10s %3d 处" % (TABLES[t.name]["cn"], len(c)))
    else:
        print("[i] 没给 --big，BASIC 保持原样，只生成快照。")

    common = dict(big_json=args.big, small_json=args.small,
                  big_name=args.big_name, small_name=args.small_name,
                  scheme_name=args.scheme, myisamchk_exe=_myisamchk(), port=CFG["port"],
                  backup_root=str(app_dir() / "backups"))

    rc = lf.run_lf_jobs(str(db), write=False, **common)
    if rc:
        die("预演失败（返回码 %d）" % rc)
    if not args.yes:
        return

    if not guard_write(args.force, args.stop_service, db,
                       jobs[0][0] if jobs else Table("generat")):
        return
    try:
        for t, c in jobs:
            bak = backup(db, t, "before_lf_basic_%s" % t.name)
            print("[*] BASIC·%s：备份 %s" % (TABLES[t.name]["cn"], bak.name))
            write_changes(db, t, c)
            recs2, _ = t.read(db)
            idx = {tuple(r[k] for k in t.key): r for r in recs2}
            wrong = [x for x in c
                     if t.fmt(x["field"], idx[x["key"]][x["field"]]) != x["new_s"]]
            if wrong:
                die("%s 有 %d 处校验不符，请 restore %s"
                    % (TABLES[t.name]["cn"], len(wrong), bak))
            print("[√] BASIC·%s：%d 处写入成功" % (TABLES[t.name]["cn"], len(c)))

        rc = lf.run_lf_jobs(str(db), write=True, force=args.force, **common)
        if rc:
            die("潮流作业生成失败（返回码 %d）" % rc)
        print("\n[√] 方案 %s + %s(大) + %s(小) 已生成，共写入并校验快照表。"
              % (args.scheme, args.big_name, args.small_name))
    finally:
        if db_port_open() is not True:
            print("[*] 正在启动数据库服务 ...")
            if service_start():
                print("[√] 服务已启动，可以直接打开 PSASP。")
            else:
                warn("服务没起来，请执行：net start %s" % CFG["service"])


def cmd_restore(args, t):
    src = Path(args.backup)
    if not src.is_dir():
        die("备份目录不存在：%s" % src)
    db = find_db_dir(args.db, for_write=True)
    if not guard_write(args.force, args.stop_service, db, t):
        return
    for ext in (".frm", ".MYD", ".MYI"):
        f = src / (t.spec["file"] + ext)
        if f.exists():
            shutil.copy2(f, Path(db) / f.name)
            print("[*] 已还原 %s" % f.name)
    print("[√] 还原完成。")


# --------------------------------------------------------------------------
def main(default_table=None):
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

    ap = argparse.ArgumentParser(
        description="PSASP7 元件数据批量编辑（直读直写 cdb_* 表）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：\n"
               "  python psasp_data.py load list\n"
               "  python psasp_data.py load set LD2 P=1.488 Q=0.155 --yes\n")
    ap.add_argument("--db", help=r"工程数据目录，如 D:\...\.program\A1_Grid\db（默认自动找）")
    ap.add_argument("--port", type=int, help="MySQL 端口（默认自动探测）")
    ap.add_argument("--service", help="MySQL 服务名（默认自动探测）")
    ap.add_argument("--home", help=r"PSASP 安装目录（装到非默认盘时用），如 E://PSASP7")
    sub = ap.add_subparsers(dest="table", required=not default_table)

    def add_common(p):
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.add_argument("--yes", action="store_true", help="真正写盘（默认只预演）")
        p.add_argument("--force", action="store_true", help="跳过环境检查（仅用于副本测试）")
        p.add_argument("--stop-service", action="store_true", help="自动停止 MySQL 服务再写")

    tables = list(TABLES) if not default_table else [default_table]
    if not default_table:
        p = sub.add_parser("tables", help="列出支持的表")
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a: cmd_tables(a))

        p = sub.add_parser("env", help="诊断：显示自动发现的路径/端口/服务名")
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a: cmd_env(a))

        p = sub.add_parser("config", help="查看/保存安装路径等持久配置")
        p.add_argument("--set-home", dest="cfg_home", metavar="目录",
                       help=r"写入 PSASP 安装目录，如 E://PSASP7")
        p.add_argument("--set-port", dest="cfg_port", type=int, metavar="端口",
                       help="写入 MySQL 端口")
        p.add_argument("--set-service", dest="cfg_service", metavar="服务名",
                       help="写入 MySQL 服务名")
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a: cmd_config(a))

        p = sub.add_parser("find", help="全盘搜索 PSASP 安装目录")
        p.add_argument("--max-depth", dest="max_depth", type=int, default=4,
                       help="扫描深度（默认 4）")
        p.add_argument("--save", action="store_true", help="把找到的第一个写入配置")
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a: cmd_find(a))

        p = sub.add_parser("jobs", help="写入 N-1 / N-2 / 国标短路 / 暂态故障作业")
        p.add_argument("--case", help="题目 JSON（自动读取暂态故障参数）")
        p.add_argument("--lf-job", dest="lf_job", default="作业_1",
                       help="基准潮流作业名（默认 作业_1）")
        p.add_argument("--duration", type=float, help="暂态总时长(s)")
        p.add_argument("--fault-line", dest="fault_line", help="故障线路名，如 L36_1")
        p.add_argument("--fault-pct", dest="fault_pct", type=int, help="故障位置 K%%")
        p.add_argument("--faults", help="故障序列，如 2.0-2.2:ABG,2.5-2.8:ABG,2.8-10.0:OPEN")
        p.add_argument("--line-limit", dest="line_limit", type=int, default=80,
                       help="N-1/N-2 监视阈值%% (默认 80)")
        add_common(p)
        p.set_defaults(func=lambda a: cmd_jobs(a))

        p = sub.add_parser("import", help="导入改值 JSON（可跨表，按名字自动分派）")
        p.add_argument("json", help="JSON 文件路径")
        add_common(p)
        p.set_defaults(func=lambda a: cmd_import(a))

        p = sub.add_parser("lf-jobs", help="生成 方案1 + 作业_1(大)/作业_2(小) 及独立快照")
        p.add_argument("--big", help="大方式改值 JSON（先写入 BASIC）")
        p.add_argument("--small", help="小方式改值 JSON")
        p.add_argument("--big-name", dest="big_name", default="作业_1",
                       help="大方式潮流作业名（默认 作业_1）")
        p.add_argument("--small-name", dest="small_name", default="作业_2",
                       help="小方式潮流作业名（默认 作业_2）")
        p.add_argument("--scheme", default="1", help="方案名（默认 1）")
        add_common(p)
        p.set_defaults(func=lambda a: cmd_lf_jobs(a))

    for name in tables:
        cn = TABLES[name]["cn"]
        tp = sub.add_parser(name, help="%s（%s）" % (cn, TABLES[name]["file"]))
        tsub = tp.add_subparsers(dest="cmd", required=True)

        p = tsub.add_parser("list", help="列出全部%s" % cn)
        add_common(p)
        p.set_defaults(func=lambda a, n=name: cmd_list(a, Table(n)))

        p = tsub.add_parser("info", help="查看%s表信息" % cn)
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a, n=name: cmd_info(a))

        p = tsub.add_parser("verify", help="校验数据完整性")
        p.add_argument("--db", help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        p.set_defaults(func=lambda a, n=name: cmd_verify(a, Table(n)))

        p = tsub.add_parser("export", help="导出 CSV")
        p.add_argument("csv")
        p.add_argument("--cn", action="store_true", help="中文表头")
        add_common(p)
        p.set_defaults(func=lambda a, n=name: cmd_export(a, Table(n)))

        p = tsub.add_parser("apply", help="把 CSV 回写数据库")
        p.add_argument("csv")
        add_common(p)
        p.set_defaults(func=lambda a, n=name: cmd_apply(a, Table(n)))

        p = tsub.add_parser("set", help="改单条记录的若干字段")
        p.add_argument("name", help="记录名称，如 LD2")
        p.add_argument("pairs", nargs="+", help="字段=值，如 P=1.488 Q=0.155")
        p.add_argument("--group", help="数据组（默认 BASIC）")
        add_common(p)
        p.set_defaults(func=lambda a, n=name: cmd_set(a, Table(n)))

        if name == "bus":
            p = tsub.add_parser("rename", help="给母线改名（仅限未接线、未上图）")
            p.add_argument("old", nargs="?", help="原母线名，如 Bus1*1")
            p.add_argument("new", nargs="?", help="新母线名，如 Bus10")
            p.add_argument("--map", help="批量改名映射 CSV（两列：旧名,新名）")
            p.add_argument("--with-slg", action="store_true",
                           help="同时改单线图里的图元名（会备份 .slg）")
            add_common(p)
            p.set_defaults(func=lambda a, n=name: cmd_rename(a, Table(n)))

            p = tsub.add_parser("sync-node",
                                help="把节点表 cdb_node 的名字按 ID 对齐到母线表")
            add_common(p)
            p.set_defaults(func=lambda a, n=name: cmd_sync_node(a, Table(n)))

        if name == "t2w":
            p = tsub.add_parser("direction", help="检查/翻转变压器 I-J 方向（不改名字）")
            add_common(p)
            p.set_defaults(func=lambda a, n=name: cmd_direction(a, Table(n)))

        if name in ("acline", "t2w", "generat", "load"):
            p = tsub.add_parser("autoname",
                                help="自动命名：线路 L12_1 / 变压器 T1~Tn / 发电机 G7 / 负荷 LD2")
            p.add_argument("--fix-direction", action="store_true",
                           help="变压器方向反了时自动翻转 I/J、接线、零序、变比")
            p.add_argument("--normalize-direction", dest="normalize_direction",
                           action="store_true",
                           help="交流线统一 I小→J大（换 I/J 与 I_Break/J_Break），"
                                "并按 _1/_2 规范 ID_No=0/1（要求母线名已是 Bus1..BusN）")
            p.add_argument("--seq", action="store_true",
                           help="负荷改用顺序编号 LD1..LDn")
            p.add_argument("--bus", action="store_true",
                           help="发电机按母线号命名 G7/G8（默认 G0 + G1..Gn）")
            p.add_argument("--slack-bus", dest="slack_bus", metavar="母线",
                           help="指定平衡机所在的母线，如 Bus1（命名为 G0）")
            add_common(p)
            p.set_defaults(func=lambda a, n=name: cmd_autoname(a, Table(n)))

        p = tsub.add_parser("restore", help="从备份还原")
        p.add_argument("backup")
        add_common(p)
        p.set_defaults(func=lambda a, n=name: cmd_restore(a, Table(n)))

    args = ap.parse_args()
    if getattr(args, "home", None):
        os.environ["PSASP_HOME"] = args.home
    if getattr(args, "port", None):
        CFG["port"] = args.port
        os.environ["PSASP_PORT"] = str(args.port)
    if getattr(args, "service", None):
        CFG["service"] = args.service
        os.environ["PSASP_SERVICE"] = args.service
    args.func(args)


if __name__ == "__main__":
    main()
