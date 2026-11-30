#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PSASP7 数据批量录入 · 交互式菜单

    python psasp_menu.py

流程：选工程 → 选元件 → 选操作 → 预览 → y/n 写入

约定
----
* 所有写入都走 psasp_data.py 里的同一套校验：PSASP 必须已关闭、MySQL 服务要停、
  自动备份、写完回读校验。
* JSON 里的名字必须和库里完全一致，对不上就整批不写，先把问题列出来。
* 任何输入输错都会给示例，按回车重来，不会退出。
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psasp_data as core  # noqa: E402

VERSION = "1.0.0"

# 单线图排版模块：优先 exe 同级（打包后已内嵌，源码运行时才需要），可用 PSASP_LAYOUT_DIR 指定
for _cand in (core.app_dir(),
              Path(os.environ.get("PSASP_LAYOUT_DIR", "")) if os.environ.get("PSASP_LAYOUT_DIR") else None,
              Path(__file__).resolve().parent):
    if _cand and (_cand / "slg_layout.py").exists():
        if str(_cand) not in sys.path:
            sys.path.insert(0, str(_cand))
        break
try:
    import slg_layout as slg_lay  # noqa: E402
except Exception:
    slg_lay = None


# --------------------------------------------------------------------------
# 输入小工具
# --------------------------------------------------------------------------
_SERVICE_OK = False

# JSON 默认放在程序所在目录（跟着 exe 走，换机器不用改）；可用 PSASP_JSON_DIR 覆盖
JSON_DIR = Path(os.environ.get("PSASP_JSON_DIR") or core.app_dir())


def ensure_json_dir():
    try:
        JSON_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print("  [!] 建不了目录 %s：%s" % (JSON_DIR, e))
        return False
    return True


def list_json_files():
    """递归扫描（包含 cases 之类的子目录）。"""
    if not JSON_DIR.is_dir():
        return []
    skip = {"名字映射.json", "名字清单.json"}
    files = [f for f in JSON_DIR.rglob("*.json")
             if f.is_file() and f.name not in skip]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return files


MAP_FILE = JSON_DIR / "名字映射.json"


def load_name_map():
    """{标准名: 本工程里的实际名字}"""
    if not MAP_FILE.exists():
        return {}
    try:
        d = json.loads(MAP_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        print("  [!] 名字映射.json 解析失败：%s" % e)
        return {}
    if not isinstance(d, dict):
        print("  [!] 名字映射.json 应是 {\"标准名\": \"本工程名字\"}")
        return {}
    return {str(k): str(v) for k, v in d.items() if not str(k).startswith("_")}


def dump_names(db):
    """把本工程所有元件名导出，方便照着写映射。"""
    cls()
    print("【导出名字清单】")
    if not ensure_json_dir():
        pause()
        return
    out = {"_说明": "右边是本工程的实际名字；在名字映射.json 里写 {\"标准名\": \"这些名字\"}"}
    for name in ORDER:
        tt = core.Table(name)
        if not (db / (tt.spec["file"] + ".MYD")).exists():
            continue
        try:
            recs, _ = tt.read(db)
        except SystemExit:
            continue
        out[tt.name] = [r[tt.key[0]] for r in recs]
    f = JSON_DIR / "名字清单.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  已导出：%s" % f)
    print()
    for k, v in out.items():
        if k.startswith("_"):
            continue
        print("  %-8s %d 个：%s" % (k, len(v), "、".join(v[:8]) + ("…" if len(v) > 8 else "")))
    print()
    print("  照着它写 名字映射.json，例如：")
    print('      {"L12_1": "线路一", "Bus1": "1号母线", "T1": "主变1"}')
    pause()


def cls():
    print("\n" + "=" * 66)


def ask_num(prompt, valid, example, back="0"):
    """让用户输入一个编号；输错给示例并重来。"""
    valid = set(str(v) for v in valid)
    while True:
        raw = input(prompt).strip()
        if raw in valid:
            return raw
        print("  [!] 没有这个选项。示例：%s" % example)
        if back:
            print("      输入 0 返回。")


def ask_yes(prompt, default=False):
    tip = "[Y/n]" if default else "[y/N]"
    while True:
        raw = input("%s %s: " % (prompt, tip)).strip().lower()
        if raw == "":
            return default
        if raw in ("n", "no", "0"):
            return False
        if raw in ("y", "yes", "1"):
            return True
        print("  [!] 请输入 y 或 n（直接回车 = %s）" % ("是" if default else "否"))


def ask_service():
    """停服务只问一次，默认回车=是；本次运行内记住同意。"""
    global _SERVICE_OK
    if _SERVICE_OK is True:
        return True
    print("  （停服务只为写盘，写完会自动启回来）")
    if ask_yes("  现在停止 MySQL 服务", default=True):
        _SERVICE_OK = True
        return True
    return False


def pause():
    input("\n  按回车继续...")


def is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """以管理员身份重新启动自己（exe 和 .py 两种情况都支持）。"""
    import ctypes
    if getattr(sys, "frozen", False):
        exe, args = sys.executable, sys.argv[1:]
    else:
        exe = sys.executable
        args = [str(Path(__file__).resolve())] + sys.argv[1:]
    params = " ".join('"%s"' % a for a in args)
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return r > 32


def ns(**kw):
    """给 core 的函数造一个 argparse 风格的参数对象。"""
    import argparse
    return argparse.Namespace(**kw)


# --------------------------------------------------------------------------
# 选择工程
# --------------------------------------------------------------------------
def list_projects():
    seen, out = set(), []
    for name, p in core.all_projects():
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append((p, name))
    # 按最近改动排序
    out.sort(key=lambda x: core.real_mtime(x[0]), reverse=True)
    return out


def ask_manual_project():
    """手动指定工程数据目录（自动识别不到时用）。"""
    print()
    print("  输入工程的数据目录（里面要有 cdb_*.MYD），例如：")
    print('      E:\\课程设计\\A1\\db')
    try:
        raw = input("  目录：").strip().strip('"')
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw:
        return None
    p = Path(raw)
    if p.name.lower() != "db" and (p / "db").is_dir():
        p = p / "db"
    if not core.is_project_dir(p):
        print("  [x] 这个目录下没有 cdb_*.MYD：%s" % p)
        return None
    core.save_config({"last_db": str(p)})      # 记住，下次直接出现在列表里
    print("  [√] 已记住这个工程")
    return p


def choose_project():
    projs = list_projects()
    if not projs:
        print("\n[x] 没找到已打开的工程。")
        print("    可以现在手动指定工程目录，或先用 PSASP 打开一次工程。")
        p = ask_manual_project()
        pause()
        return p

    cls()
    print("【1/3】选择工程")
    print()
    for i, (p, name) in enumerate(projs, 1):
        cnt = []
        for tname in core.TABLES:
            f = p / (core.TABLES[tname]["file"] + ".MYD")
            if f.exists():
                try:
                    n = len(f.read_bytes()) // core.Table(tname).rec_len
                    cnt.append("%s%d" % (core.TABLES[tname]["cn"], n))
                except Exception:
                    pass
        print("  %d) %-10s %s" % (i, p.parent.name, p))
        print("      %s" % ("，".join(cnt) if cnt else "（空工程）"))
    print("  9) 手动输入工程目录")
    print("  0) 退出")
    print()
    sel = ask_num("请选择工程 [0-%d]：" % len(projs),
                  list(range(0, len(projs) + 1)) + [9], "输入 1 或 2")
    if sel == "0":
        return None
    if sel == "9":
        p = ask_manual_project()
        pause()
        return p
    return projs[int(sel) - 1][0]


# --------------------------------------------------------------------------
# 选择元件
# --------------------------------------------------------------------------
ORDER = ["bus", "acline", "t2w", "generat", "load"]


def choose_table(db):
    cls()
    print("【2/3】选择元件类型")
    print()
    for i, name in enumerate(ORDER, 1):
        spec = core.TABLES[name]
        f = db / (spec["file"] + ".MYD")
        if f.exists():
            n = len(f.read_bytes()) // core.Table(name).rec_len
            info = "%d 条" % n
        else:
            info = "本工程没有"
        print("  %d) %-10s %-8s %s" % (i, name, spec["cn"], info))
    print("  6) 智能重命名（自动检测交流线 / 变压器）")
    print("  7) 导入 JSON 改数值（从 psasp_auto 目录选文件）")
    print("  8) 整理单线图标签位置（压图标 / 字叠字）")
    print("  9) 重新选工程")
    print("  0) 退出")
    print()
    sel = ask_num("请选择 [0-9]：", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], "输入 1 = 母线")
    if sel == "0":
        return None, None
    if sel == "9":
        return "back", None
    if sel == "6":
        smart_rename(db)
        return "again", None
    if sel == "7":
        import_json_flow(db)
        return "again", None
    if sel == "8":
        layout_flow(db)
        return "again", None
    name = ORDER[int(sel) - 1]
    if not (db / (core.TABLES[name]["file"] + ".MYD")).exists():
        print("\n  [!] 这个工程里没有「%s」表。" % core.TABLES[name]["cn"])
        pause()
        return "back", None
    return name, core.Table(name)


# --------------------------------------------------------------------------
# 显示 / 预览
# --------------------------------------------------------------------------
def show_list(t, db):
    recs, _ = t.read(db)
    rows = [{c: (t.fmt(c, r[c]) if t.fields[c]["kind"] == "dbl" else r[c])
             for c in t.view} for r in recs]
    cls()
    print("【%s】共 %d 条" % (core.TABLES[t.name]["cn"], len(rows)))
    print()
    core.table_out(rows, t.view)
    pause()


def preview_changes(t, changes):
    print("\n  将要修改 %d 处：" % len(changes))
    print()
    core.table_out([{"记录": "/".join(c["key"]), "字段": c["field"],
                     "原值": c["old_s"], "新值": c["new_s"]} for c in changes],
                   ["记录", "字段", "原值", "新值"])


# --------------------------------------------------------------------------
# 写入（统一走 psasp_data 的校验与备份）
# --------------------------------------------------------------------------
def confirm_and_write(db, t, changes):
    preview_changes(t, changes)
    if not ask_yes("\n  确认写入", default=True):
        print("  已取消，未写盘。")
        pause()
        return

    # 环境检查：软件必须关；服务要停
    if core.psasp_running():
        print("\n  [x] PSASP 还开着，请先关闭软件。")
        pause()
        return
    stop = False
    if core.db_port_open() is True:
        print("\n  MySQL 服务在运行，写入前需要停止它（需要管理员权限）。")
        if not is_admin():
            print("  [!] 当前不是管理员身份，停不了服务。")
            if ask_yes("  以管理员身份重新启动本程序"):
                if relaunch_as_admin():
                    print("  已发起提权，请在弹出的窗口里继续。")
                    sys.exit(0)
                print("  [x] 提权失败，请右键“以管理员身份运行”。")
            pause()
            return
        if not ask_yes("  现在停止服务并继续"):
            print("  已取消。")
            pause()
            return
        stop = True

    try:
        if not core.guard_write(False, stop, db, t):
            pause()
            return
        bak = core.backup(db, t, "before_menu")
        print("\n  [*] 已备份到 %s" % bak)
        core.write_changes(db, t, changes)
        recs2, _ = t.read(db)
        idx = {tuple(r[k] for k in t.key): r for r in recs2}
        bad = [c for c in changes
               if t.fmt(c["field"], idx[c["key"]][c["field"]]) != c["new_s"]]
        if bad:
            print("\n  [x] 有 %d 处校验不符，请用 restore 回滚：%s" % (len(bad), bak))
        else:
            print("  [√] 全部 %d 处写入成功并已回读校验。" % len(changes))
            if core.db_port_open() is not True:
                print("  [*] 正在启动数据库服务 ...")
                if core.service_start():
                    print("  [√] 服务已启动，可以直接打开 PSASP。")
                else:
                    print("  [!] 服务没起来，请手动执行：net start %s" % core.CFG["service"])
    except SystemExit:
        print("\n  [x] 写入被中止（见上面的提示）。")
    pause()


# --------------------------------------------------------------------------
# JSON 批量改数值
# --------------------------------------------------------------------------
def json_template(t, db):
    recs, _ = t.read(db)
    out = {}
    for r in recs:
        key = r[t.key[0]] if len(t.key) == 1 else "%s/%s" % (r[t.key[0]], r[t.key[1]])
        out[key] = {c: (round(r[c], t.fields[c]["dec"])
                        if t.fields[c]["kind"] == "dbl" else r[c])
                    for c in t.write if t.fields[c]["kind"] in ("dbl", "int")}
    if not ensure_json_dir():
        pause()
        return
    f = JSON_DIR / ("json模板_%s.json" % t.name)
    f.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n  已生成模板：%s" % f.resolve())
    print("  改完数值再选「用 JSON 批量改数值」导回来。")
    print("\n  前两行长这样：")
    for i, line in enumerate(f.read_text(encoding="utf-8").splitlines()[:12]):
        print("    " + line)
    pause()


def read_json_text():
    print("\n  把 JSON 粘进来，最后单独一行输入 END 结束；")
    print("  也可以直接输入文件路径（.json）。")
    first = input("\n  > ").strip()
    if first.lower().endswith(".json") or Path(first).exists():
        p = Path(first.strip('"'))
        if not p.exists():
            print("  [x] 文件不存在：%s" % p)
            return None
        return p.read_text(encoding="utf-8")
    lines = [first]
    while True:
        line = input()
        if line.strip().upper() == "END":
            break
        lines.append(line)
    return "\n".join(lines)


def apply_json(db, t, text=None, label=""):
    cls()
    print("【用 JSON 批量改数值 · %s】%s" % (core.TABLES[t.name]["cn"], label))
    if text is None:
        text = read_json_text()
    if not text:
        return
    try:
        data = json.loads(text)
    except Exception as e:
        print("\n  [x] JSON 格式不对：%s" % e)
        print("  示例：")
        print('      {"Bus3": {"基准电压": 230}, "Bus4": {"电压上限": 252}}')
        pause()
        return
    if not isinstance(data, dict) or not data:
        print("\n  [x] 最外层要是对象，形如 {\"名字\": {\"字段\": 值}}")
        pause()
        return
    if any(k in data for k in ("case_id", "corridors", "buses", "line_type")):
        print("\n  [x] 这是【方案定义文件】（含 case_id / buses / corridors），不是改值文件。")
        print("      它是给算参脚本用的源数据；本工具导入的是「元件名 → 字段值」，例如：")
        print('          {"L12_1": {"R1": 0.00143, "X1": 0.00815}, "LD2": {"P": 1.488}}')
        print("      这类文件可以先用「导出 JSON 模板」生成骨架，再照着填。")
        pause()
        return

    recs, _ = t.read(db)
    index = {}
    for r in recs:
        index[r[t.key[0]]] = r
        if len(t.key) > 1:
            index["%s/%s" % (r[t.key[0]], r[t.key[1]])] = r

    rev = {v: k for k, v in t.labels.items()}
    rows, missing, badfield = [], [], []
    for key, fields in data.items():
        key = str(key).strip()
        if key not in index:
            missing.append(key)
            continue
        rec = index[key]
        row = {t.key[0]: rec[t.key[0]], "__line__": key}
        if len(t.key) > 1:
            row[t.key[1]] = rec[t.key[1]]
        if not isinstance(fields, dict):
            badfield.append("%s：值应该是 {字段: 数值}" % key)
            continue
        for fname, val in fields.items():
            fname = str(fname).strip()
            f = t.alias.get(fname) or rev.get(fname) or fname
            if f not in t.write:
                badfield.append("%s：没有可改字段「%s」" % (key, fname))
                continue
            row[f] = val
        rows.append(row)

    if missing:
        print("\n  [x] 这些名字库里没有，整批不写（防止写错元件）：")
        for m in missing:
            print("      %s" % m)
        print("\n  现有名字举例：%s" % "、".join(list(index)[:6]))
        pause()
        return
    if badfield:
        print("\n  [x] 字段有问题，整批不写：")
        for b in badfield:
            print("      %s" % b)
        print("\n  可改字段：%s" % "、".join(t.write))
        pause()
        return

    changes, errors = core.diff(recs, rows, t)
    if errors:
        print("\n  [x] 数据有问题：")
        for e in errors:
            print("      %s" % e)
        pause()
        return
    if not changes:
        print("\n  没有需要修改的内容（值都一样）。")
        pause()
        return
    confirm_and_write(db, t, changes)


# --------------------------------------------------------------------------
# 改名（母线）
# --------------------------------------------------------------------------
def run_rename(db, pairs, with_slg):
    import tempfile
    tmp = Path(tempfile.gettempdir()) / "psasp_rename.csv"
    tmp.write_text("旧名,新名\n" + "\n".join("%s,%s" % p for p in pairs), encoding="utf-8-sig")
    args = ns(db=str(db), old=None, new=None, map=str(tmp),
              with_slg=with_slg, yes=False, force=False, stop_service=False,
              group=None)
    try:
        core.cmd_rename(args, core.Table("bus"))
    except SystemExit:
        pause()
        return False
    if not ask_yes("\n  按这个方案改名", default=True):
        print("  已取消。")
        pause()
        return False

    if core.psasp_running():
        print("\n  [x] PSASP 还开着，请先关闭软件。")
        pause()
        return False
    stop = False
    if core.db_port_open() is True:
        if not is_admin():
            print("\n  [!] 当前不是管理员身份，停不了服务。")
            if ask_yes("  以管理员身份重新启动本程序"):
                if relaunch_as_admin():
                    print("  已发起提权，请在弹出的窗口里继续。")
                    sys.exit(0)
            pause()
            return False
        if not ask_service():
            print("  已取消。")
            pause()
            return False
        stop = True

    args.yes, args.stop_service = True, stop
    try:
        core.cmd_rename(args, core.Table("bus"))
    except SystemExit:
        pause()
        return False
    if core.db_port_open() is not True:
        print("\n  [*] 正在启动数据库服务 ...")
        if core.service_start():
            print("  [√] 服务已启动，可以直接打开 PSASP。")
        else:
            print("  [!] 服务没起来，请手动执行：net start %s" % core.CFG["service"])
    pause()
    return True


def rename_one(db):
    recs, _ = core.Table("bus").read(db)
    names = [r["Bus_Name"] for r in recs]
    cls()
    print("【单个改名】现有母线：")
    print("  " + "、".join(names))
    print()
    old = input("  原母线名：").strip()
    if old not in names:
        print("\n  [x] 没有这条母线。示例：输入 Bus1")
        pause()
        return
    new = input("  新母线名：").strip()
    if not new:
        print("\n  [x] 新名字不能为空。示例：输入 母线1")
        pause()
        return
    with_slg = ask_yes("  如果它已经画在单线图上，是否同时改图里的名字", default=True)
    run_rename(db, [(old, new)], with_slg)


def plan_auto_rename(names):
    """纯函数：给定现有名字，算出 [(旧, 新)]，自动跳过已占用。"""
    import re
    pat = re.compile(r"^(.*?)\*(\d+)$")
    copies = []
    for n in names:
        m = pat.match(n)
        if m:
            copies.append((n, m.group(1), int(m.group(2))))
    if not copies:
        return []
    copies.sort(key=lambda x: (x[1], x[2]))
    occupied = set(names) - {c[0] for c in copies}
    plan = []
    for old, base, _ in copies:
        m = re.search(r"(\d+)$", base)
        prefix = base[:m.start()] if m else base
        i = int(m.group(1)) + 1 if m else 1
        while ("%s%d" % (prefix, i)) in occupied:
            i += 1
        cand = "%s%d" % (prefix, i)
        occupied.add(cand)
        plan.append((old, cand))
    return plan


def auto_rename(db):
    """把 Bus1*2、Bus1*3… 这类复制体按序号自动改名，跳过已占用的名字。"""
    import re
    recs, _ = core.Table("bus").read(db)
    names = [r["Bus_Name"] for r in recs]
    pat = re.compile(r"^(.*?)\*(\d+)$")
    copies = []
    for n in names:
        m = pat.match(n)
        if m:
            copies.append((n, m.group(1), int(m.group(2))))
    plan = plan_auto_rename(names)
    if not plan:
        cls()
        print("【自动编号改名】")
        print("\n  没有找到形如 Bus1*2 的复制体。")
        print("  先用软件复制母线，命名会是 原名*1、原名*2…")
        pause()
        return

    cls()
    print("【自动编号改名】跳过已占用的名字")
    print()
    core.table_out([{"原名字": a, "新名字": b} for a, b in plan], ["原名字", "新名字"])
    with_slg = ask_yes("\n  这些母线若已画在图上，是否同时改图里的名字", default=True)
    run_rename(db, plan, with_slg)


def sync_node(db):
    """节点表 cdb_node 的名字按 ID 对齐到母线表（改完名下框框还是旧名字时用）。"""
    args = ns(db=str(db), old=None, new=None, map=None, with_slg=False,
              yes=False, force=False, stop_service=False, group=None)
    cls()
    print("【节点表对齐】节点表 cdb_node → 母线表 cdb_bus（按 ID）")
    print()
    try:
        core.cmd_sync_node(args, core.Table("bus"))
    except SystemExit:
        pause()
        return
    if not ask_yes("\n  按上面的清单修正", default=True):
        print("  已取消。")
        pause()
        return
    if core.psasp_running():
        print("\n  [x] PSASP 还开着，请先关闭软件。")
        pause()
        return
    stop = False
    if core.db_port_open() is True:
        if not is_admin():
            print("\n  [!] 当前不是管理员身份，停不了服务。")
            if ask_yes("  以管理员身份重新启动本程序"):
                if relaunch_as_admin():
                    sys.exit(0)
            pause()
            return
        if not ask_service():
            pause()
            return
        stop = True
    args.yes, args.stop_service = True, stop
    try:
        core.cmd_sync_node(args, core.Table("bus"))
    except SystemExit:
        pass
    pause()


def autoname_flow(db, t, idx=None, total=None):
    """自动命名：交流线 L{小}{大}_n，变压器 T1~Tn（可顺带翻转方向）。"""
    args = ns(db=str(db), fix_direction=False, yes=False, force=False,
              stop_service=False, group=None, bus=False, slack_bus=None)
    cls()
    if idx and total:
        print("【自动命名 %d/%d】%s（还剩 %d 类）"
              % (idx, total, core.TABLES[t.name]["cn"], total - idx))
    else:
        print("【自动命名】%s" % core.TABLES[t.name]["cn"])
    print()
    if t.name == "generat":
        sb = input("  平衡机（Slack）在哪条母线？直接回车 = 按节点类型自动判断（例：Bus1）：").strip()
        if sb:
            args.slack_bus = sb
    try:
        core.cmd_autoname(args, t)
    except SystemExit:
        pause()
        return
    if not ask_yes("\n  按上面的方案改名", default=True):
        print("  已取消。")
        pause()
        return
    if t.name == "t2w":
        rev = []
        try:
            recs, _ = t.read(db)
            buses, _ = core.Table("bus").read(db)
            kv = {r["Bus_Name"]: r["Base_kV"] for r in buses}
            items, _ = core.plan_t2w_names(recs, kv)
            rev = [it for it in items if it["rev"]]
        except SystemExit:
            pass
        if rev:
            print("\n  有 %d 台方向反了（I 侧是高压）：%s"
                  % (len(rev), "、".join(it["old"] for it in rev)))
            args.fix_direction = ask_yes("  一并翻转吗（I/J、接线、零序、变比）")
        else:
            print("\n  方向都正常（I 侧都是低压侧），不需要翻转。")
    if core.psasp_running():
        print("\n  [x] PSASP 还开着，请先关闭软件。")
        pause()
        return
    stop = False
    if core.db_port_open() is True:
        if not is_admin():
            print("\n  [!] 当前不是管理员身份，停不了服务。")
            if ask_yes("  以管理员身份重新启动本程序"):
                if relaunch_as_admin():
                    sys.exit(0)
            pause()
            return
        if not ask_service():
            pause()
            return
        stop = True
    args.yes, args.stop_service = True, stop
    try:
        core.cmd_autoname(args, t)
    except SystemExit:
        pass
    if idx and total and idx < total:
        input("\n  按回车处理下一类（还有 %d 类）..." % (total - idx))
    else:
        pause()


def smart_rename(db):
    """第二层入口：自动检测哪些元件可以智能重命名。"""
    cls()
    print("【智能重命名 · 自动检测】")
    print()
    info = {}
    for name in ("acline", "t2w", "generat", "load"):
        if not (db / (core.TABLES[name]["file"] + ".MYD")).exists():
            continue
        try:
            recs, _ = core.Table(name).read(db)
        except SystemExit:
            continue
        if name == "acline":
            plan, _ = core.plan_acline_names(recs)
        elif name == "t2w":
            buses, _ = core.Table("bus").read(db)
            kv = {r["Bus_Name"]: r["Base_kV"] for r in buses}
            plan, _ = core.plan_t2w_names(recs, kv)
        elif name == "generat":
            plan, _ = core.plan_generat_names(recs)      # 与 autoname 同一套规则
        else:
            plan, _ = core.plan_unit_names(recs, "LD")
        need = [p for p in plan if p["old"] != p["new"]]
        info[name] = (len(recs), len(need), need)

    # 母线：只有"复制体"（名字带 *）才有确定的编号规则
    bus_total, bus_copies = 0, []
    if (db / (core.TABLES["bus"]["file"] + ".MYD")).exists():
        try:
            buses, _ = core.Table("bus").read(db)
            bus_total = len(buses)
            bus_copies = [r["Bus_Name"] for r in buses if "*" in r["Bus_Name"]]
        except SystemExit:
            pass

    if not info and not bus_total:
        print("  这个工程没有可重命名的元件。")
        pause()
        return
    for name, (total, need, lst) in info.items():
        sample = "、".join(p["old"] for p in lst[:4]) or "无"
        print("  %-10s 共 %2d 条，%2d 条名字不规范（如 %s）"
              % (core.TABLES[name]["cn"], total, need, sample))
    print("  %-10s 共 %2d 条，%2d 条是复制体（名字带 *，如 %s）"
          % ("母线", bus_total, len(bus_copies),
             "、".join(bus_copies[:4]) if bus_copies else "无"))
    print()

    has_work = any(v[1] for v in info.values()) or bus_copies
    if not has_work:
        print("  没有需要处理的：前四项名字都规范，母线也没有复制体。")
        print("  （母线名是标识符，拓扑上没有「应该叫什么」，只能按你的习惯定）")
        pause()
        return

    print("  1) 只处理交流线")
    print("  2) 只处理变压器")
    print("  3) 只处理发电机")
    print("  4) 只处理负荷")
    print("  5) 母线复制体编号（Bus1*2 → 顺延的 BusN）")
    print("  9) 1~4 项都处理（不含母线；母线见第 5 项）")
    print("  0) 返回")
    sel = ask_num("\n请选择：", [0, 1, 2, 3, 4, 5, 9],
                  "输入 9 = 前四项全做，5 = 母线复制体")
    if sel == "0":
        return
    if sel == "5":
        if not bus_copies:
            print("\n  没有母线复制体，不需要处理。")
            pause()
            return
        auto_rename(db)
        return
    names = {"1": ["acline"], "2": ["t2w"], "3": ["generat"], "4": ["load"],
             "9": ["acline", "t2w", "generat", "load"]}[sel]
    todo = [n for n in names if n in info and info[n][1] > 0]
    if not todo:
        print("\n  这几类名字都已经规范，没有需要改的。")
        pause()
        return
    for i, name in enumerate(todo, 1):
        autoname_flow(db, core.Table(name), i, len(todo))


def _map_field(tt, f):
    rev = {v: k for k, v in tt.labels.items()}
    return tt.alias.get(f) or rev.get(f) or f


def build_json_jobs(db, data):
    """把 {名字: {字段: 值}} 按名字分派到各元件表，返回 (jobs, unknown, ambiguous)。"""
    tables = {}
    for name in ORDER:
        tt = core.Table(name)
        if not (db / (tt.spec["file"] + ".MYD")).exists():
            continue
        try:
            recs, _ = tt.read(db)
        except SystemExit:
            continue
        tables[name] = (tt, recs, {r[tt.key[0]]: r for r in recs})

    groups = {}
    unknown, ambiguous = [], []
    for key, fields in data.items():
        hits = [tn for tn, (tt, recs, idx) in tables.items() if key in idx]
        if not hits:
            unknown.append(key)
            continue
        if len(hits) > 1 and isinstance(fields, dict):
            cand = []
            for tn in hits:
                tt = tables[tn][0]
                if any(_map_field(tt, str(f)) in tt.write for f in fields):
                    cand.append(tn)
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
                row[_map_field(tt, str(f))] = v
            rows.append(row)
        changes, errors = core.diff(recs, rows, tt)
        jobs.append((tt, changes, errors))
    return jobs, unknown, ambiguous


def write_multi(db, jobs):
    """一次停服务，逐表备份写入并回读校验。"""
    total = sum(len(c) for _t, c, _e in jobs)
    if core.psasp_running():
        print("\n  [x] PSASP 还开着，请先关闭软件。")
        pause()
        return
    stop = False
    if core.db_port_open() is True:
        if not is_admin():
            print("\n  [!] 当前不是管理员身份，停不了服务。")
            if ask_yes("  以管理员身份重新启动本程序"):
                if relaunch_as_admin():
                    sys.exit(0)
            pause()
            return
        if not ask_service():
            pause()
            return
        stop = True
    try:
        if not core.guard_write(False, stop, db, jobs[0][0]):
            pause()
            return
        for tt, changes, _e in jobs:
            bak = core.backup(db, tt, "before_json_%s" % tt.name)
            print("  [*] %s：备份 %s" % (core.TABLES[tt.name]["cn"], bak.name))
            core.write_changes(db, tt, changes)
            recs2, _ = tt.read(db)
            idx = {tuple(r[k] for k in tt.key): r for r in recs2}
            bad = [c for c in changes
                   if tt.fmt(c["field"], idx[c["key"]][c["field"]]) != c["new_s"]]
            if bad:
                print("  [x] %s 有 %d 处校验不符，请 restore %s"
                      % (core.TABLES[tt.name]["cn"], len(bad), bak))
                pause()
                return
            print("  [√] %s：%d 处写入成功" % (core.TABLES[tt.name]["cn"], len(changes)))
        print("\n  [√] 合计 %d 处写入并回读校验通过。" % total)
    except SystemExit:
        print("  [x] 写入被中止。")
    if core.db_port_open() is not True:
        print("  [*] 正在启动数据库服务 ...")
        if core.service_start():
            print("  [√] 服务已启动，可以直接打开 PSASP。")
        else:
            print("  [!] 服务没起来，请手动执行：net start %s" % core.CFG["service"])
    pause()


def apply_json_all(db, data, label=""):
    """一个 JSON 里混着多类元件：自动分派后一起写。"""
    cls()
    print("【导入 JSON · 自动分派】%s" % label)
    print()
    jobs, unknown, ambiguous = build_json_jobs(db, data)

    if unknown:
        print("  [x] 这些名字在所有元件表里都找不到，整批不写：")
        for u in unknown[:20]:
            print("      %s" % u)
        pause()
        return
    if ambiguous:
        print("  [x] 这些名字在多张表里都有，且字段无法区分，整批不写：")
        for k, hits in ambiguous[:20]:
            print("      %-10s 出现在：%s" % (k, "、".join(core.TABLES[h]["cn"] for h in hits)))
        print("\n  可以在 JSON 里只写该元件的专有字段来区分，或拆成单表导入。")
        pause()
        return

    err = [(t, e) for t, c, e in jobs if e]
    if err:
        for t, e in err:
            print("  [x] %s：%s" % (core.TABLES[t.name]["cn"], "；".join(e[:3])))
        pause()
        return

    jobs = [(t, c, e) for t, c, e in jobs if c]
    if not jobs:
        print("  没有需要修改的内容（值都一样）。")
        pause()
        return

    print("  分派结果：")
    for t, c, _e in jobs:
        print("    %-10s %2d 条记录，%2d 处修改"
              % (core.TABLES[t.name]["cn"], len({x["key"] for x in c}), len(c)))
    print()
    for t, c, _e in jobs:
        print("  -- %s：%d 处 --" % (core.TABLES[t.name]["cn"], len(c)))
        preview_changes(t, c[:10])
        if len(c) > 10:
            print("     …还有 %d 处未显示（写入时会全部生效）" % (len(c) - 10))
        print()

    if not ask_yes("  以上全部写入", default=True):
        print("  已取消。")
        pause()
        return
    write_multi(db, jobs)


def import_json_flow(db):
    """第二层入口：从 psasp_auto 目录挑一个 json 导入。"""
    cls()
    print("【导入 JSON 改数值】")
    print("  目录：%s" % JSON_DIR)
    print()
    if not ensure_json_dir():
        pause()
        return
    files = list_json_files()
    if files:
        for i, f in enumerate(files, 1):
            st = f.stat()
            try:
                rel = f.relative_to(JSON_DIR)
            except ValueError:
                rel = f.name
            print("  %d) %-38s %6.1f KB  %s"
                  % (i, rel, st.st_size / 1024,
                     time.strftime("%m-%d %H:%M", time.localtime(st.st_mtime))))
    else:
        print("  （这个目录里还没有 json 文件）")
    print("  8) 手动粘贴 JSON")
    print("  9) 导出名字清单（对方工程名字不同时，用它做映射）")
    print("  0) 返回")
    print()
    sel = ask_num("请选择：", [0, 8, 9] + list(range(1, len(files) + 1)),
                  "输入 1 = 第一个文件")
    if sel == "0":
        return
    if sel == "9":
        dump_names(db)
        return
    text, label = None, ""
    if sel != "8":
        f = files[int(sel) - 1]
        text = f.read_text(encoding="utf-8")
        try:
            label = "文件：%s" % f.relative_to(JSON_DIR)
        except ValueError:
            label = "文件：%s" % f.name
    if text is None:
        apply_json(db, None, label)      # 手动粘贴，走原来的单表流程
        return

    try:
        data = json.loads(text)
    except Exception as e:
        print("\n  [x] JSON 格式不对：%s" % e)
        pause()
        return
    if not isinstance(data, dict) or not data:
        print("\n  [x] 最外层要是对象，形如 {\"名字\": {\"字段\": 值}}")
        pause()
        return
    if any(k in data for k in ("case_id", "corridors", "buses", "line_type")):
        print("\n  [x] 这是【方案定义文件】（含 case_id / buses / corridors），不是改值文件。")
        print("      请选 output\\...\\xxx_改值.json 这类文件。")
        pause()
        return

    mp = load_name_map()
    if mp:
        hit = [k for k in data if k in mp]
        print()
        print("  检测到名字映射.json（%d 条），本文件有 %d 个名字可以翻译。" % (len(mp), len(hit)))
        if hit and ask_yes("  先按映射把名字翻成本工程的叫法", default=True):
            data = {mp.get(k, k): v for k, v in data.items()}

    print()
    print("  1) 自动分派（推荐：一个文件里混着母线/线路/变压器/发电机/负荷也能写）")
    print("  2) 只当某一种元件导入")
    sel2 = ask_num("请选择 [1-2]：", [1, 2], "输入 1 = 自动分派")
    if sel2 == "1":
        apply_json_all(db, data, label)
        return

    print()
    print("  这个 JSON 对应哪种元件？")
    for i, name in enumerate(ORDER, 1):
        print("    %d) %s" % (i, core.TABLES[name]["cn"]))
    sel3 = ask_num("请选择 [1-5]：", [1, 2, 3, 4, 5], "输入 1 = 母线")
    name = ORDER[int(sel3) - 1]
    if not (db / (core.TABLES[name]["file"] + ".MYD")).exists():
        print("\n  [!] 这个工程里没有「%s」表。" % core.TABLES[name]["cn"])
        pause()
        return
    apply_json(db, core.Table(name), text, label=label)


def _layout_target(db):
    return db.parent / "slg" / "SLG_1.slg"


def _layout_restore(slg):
    proj = slg_lay.infer_proj_label(slg)
    baks = [b for b in slg_lay.list_backups() if proj in b.parent.name]
    if not baks:
        print("\n  没有找到 %s 的排版备份（before_layout_*）。" % proj)
        pause()
        return
    print("\n  可用备份（新 → 旧）：")
    for i, b in enumerate(baks[:10], 1):
        print("   %d) %-46s %s" % (i, b.parent.name,
              time.strftime("%m-%d %H:%M", time.localtime(b.stat().st_mtime))))
    n = min(10, len(baks))
    sel = ask_num("请选择要恢复的备份 [1-%d]：" % n, list(range(1, n + 1)), "输入 1")
    idx = int(sel) - 1
    if not 0 <= idx < len(baks):
        print("  已取消。")
        pause()
        return
    bak = baks[idx]
    print("\n  将把 %s 覆盖回：\n      %s" % (bak.parent.name, slg))
    if not ask_yes("  确认恢复", default=False):
        print("  已取消。")
        pause()
        return
    try:
        slg_lay.restore_backup(bak, slg)
    except Exception as e:
        print("  [x] 恢复失败：%s" % e)
        pause()
        return
    print("  [√] 已恢复并校验通过。回 PSASP 重新打开工程即可。")
    pause()


def layout_flow(db):
    """整理单线图标签位置：只改 SLG，不动数据库。"""
    cls()
    print("【整理单线图标签位置】")
    print()
    if slg_lay is None:
        print("  [x] 找不到 slg_layout.py，这个功能不可用。")
        print("      把它放在本程序旁边，或设 PSASP_LAYOUT_DIR 指向它所在目录。")
        pause()
        return
    slg = _layout_target(db)
    if not slg.exists():
        print("  [x] 这个工程没有单线图：%s" % slg)
        pause()
        return
    print("  文件：%s（%d 字节）" % (slg, slg.stat().st_size))
    print("  只改 SLG，不动数据库 —— 不用停 MySQL 服务。")
    print("  但请先在 PSASP 里【关闭当前工程】，改完再重新打开，")
    print("  否则软件保存时会用内存数据把 SLG 整个写回去。")
    print()
    print("  1) 安全整理（修复压图标 + 推开碰撞，保留手拖位置）")
    print("  2) 全图统一重排（所有标签按最优位置重排）")
    print("  3) 仅预览（不写盘）")
    print("  4) 从备份恢复")
    print("  0) 返回")
    sel = ask_num("\n请选择 [0-4]：", [0, 1, 2, 3, 4], "输入 1 = 安全整理")
    if sel == "0":
        return
    if sel == "4":
        _layout_restore(slg)
        return

    try:
        parsed = slg_lay.parse_slg(slg)
        before = slg_lay.count_collisions(parsed)
        changes = slg_lay.optimize_layout(parsed, relayout_all=(sel == "2"),
                                          names_only=False)
        after = slg_lay.count_collisions(parsed)
        slg_lay.print_summary(parsed, before, after, changes)
    except Exception as e:
        print("\n  [x] 解析/计算失败：%s" % e)
        pause()
        return

    if not changes:
        print("\n  布局已经很好，没有需要调整的标签。")
        pause()
        return
    if sel == "3":
        print("\n  （仅预览，未写入任何文件）")
        pause()
        return

    if core.psasp_running():
        print("\n  [!] PSASP 正在运行。请先在软件里【关闭当前工程】，")
        print("      否则它保存时会覆盖本次修改。")
        if not ask_yes("  我已关闭当前工程，继续", default=False):
            print("  已取消。")
            pause()
            return
    if not ask_yes("\n  写入以上 %d 处调整" % len(changes), default=True):
        print("  已取消。")
        pause()
        return
    try:
        bak = slg_lay.apply_changes(parsed, changes, slg_lay.infer_proj_label(slg))
    except PermissionError as e:
        print("\n  [x] 没有写权限：%s" % e)
        print("      请以管理员身份运行本程序（右键 → 以管理员身份运行）。")
        pause()
        return
    except Exception as e:
        print("\n  [x] 写入失败：%s" % e)
        pause()
        return
    print("\n  [√] 已写入并校验通过。原文件备份：")
    print("      %s" % bak)
    print("      回 PSASP 重新打开工程即可看到效果。")
    pause()


# --------------------------------------------------------------------------
# 元件菜单
# --------------------------------------------------------------------------
def table_menu(db, name, t):
    while True:
        cls()
        print("【3/3】%s · 要做什么" % core.TABLES[name]["cn"])
        print()
        if name == "bus":
            print("  0) 单个改名（Bus1 → 母线1）")
            print("  1) 用 JSON 批量改数值")
            print("  2) 自动编号改名（Bus1*2 → Bus3…，自动跳过已占用）")
            print("  3) 查看列表")
            print("  4) 导出 JSON 模板")
            print("  5) 节点表对齐（下拉框还显示旧名字时用这个）")
        else:
            print("  1) 用 JSON 批量改数值")
            print("  3) 查看列表")
            print("  4) 导出 JSON 模板")
            if name == "acline":
                print("  6) 自动命名（L12_1 / L36_2 风格）")
            if name == "t2w":
                print("  6) 自动命名 T1~Tn（含方向检查）")
            if name == "generat":
                print("  6) 自动命名（平衡机 G0，其余 G1..Gn）")
            if name == "load":
                print("  6) 自动命名 LD{母线号}（如 LD2）")
        print("  9) 返回上一层")
        print()
        sel = ask_num("请选择操作：",
                      [0, 1, 2, 3, 4, 5, 6, 9], "输入 1 = 用 JSON 改数值")
        if sel == "9":
            return
        if sel == "0" and name == "bus":
            rename_one(db)
        elif sel == "1":
            apply_json(db, t)
        elif sel == "2" and name == "bus":
            auto_rename(db)
        elif sel == "3":
            show_list(t, db)
        elif sel == "4":
            json_template(t, db)
        elif sel == "5" and name == "bus":
            sync_node(db)
        elif sel == "6" and name in ("acline", "t2w", "generat", "load"):
            autoname_flow(db, t)
        else:
            print("\n  [!] 这个元件没有该操作。")
            pause()


# --------------------------------------------------------------------------
def main():
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

    print("PSASP 课程设计工具包 · 菜单版 v%s" % VERSION)
    print("（PSASP 7.4x / Windows x64 / 修改数据需关闭软件）")

    while True:
        db = choose_project()
        if db is None:
            print("\n再见。")
            return
        while True:
            name, t = choose_table(db)
            if name is None:
                print("\n再见。")
                return
            if name == "again":
                continue
            if name == "back":
                break
            table_menu(db, name, t)


def _log_error(text):
    try:
        log = core.app_dir() / "menu_error.log"
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("\n===== %Y-%m-%d %H:%M:%S =====\n"))
            fh.write(text)
        return log
    except Exception:
        return None


if __name__ == "__main__":
    import traceback
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n\n已退出。")
    except SystemExit as e:
        if e.code not in (0, None):
            print("\n  程序已中止（原因见上）。")
            try:
                input("  按回车退出...")
            except EOFError:
                pass
    except Exception:
        tb = traceback.format_exc()
        print("\n" + tb)
        log = _log_error(tb)
        if log:
            print("  详细堆栈已写入：%s" % log)
        try:
            input("\n  程序异常（上面是堆栈）。按回车退出...")
        except EOFError:
            pass
