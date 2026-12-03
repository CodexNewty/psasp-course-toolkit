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

VERSION = "1.2.1"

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

try:
    import psasp_jobs as jobs_mod  # noqa: E402
except Exception:
    jobs_mod = None

try:
    import psasp_lf_jobs as lf_mod  # noqa: E402
except Exception:
    lf_mod = None

try:
    import docx_to_json as d2j  # noqa: E402
except (Exception, SystemExit):
    d2j = None

try:
    import psasp_calc as calc_mod  # noqa: E402
except Exception:
    calc_mod = None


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
    skip = {"名字映射.json", "名字清单.json", "菜单状态.json"}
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
        d = json.loads(MAP_FILE.read_text(encoding="utf-8-sig"))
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
    print("  （管理员窗口拖不进文件夹：把路径粘进来，或先在资源管理器 Ctrl+C 复制该文件夹再按 v）")
    try:
        raw = input("  目录（v=用剪贴板里的文件夹）：").strip().strip('"').strip("'")
    except (EOFError, KeyboardInterrupt):
        return None
    if raw.lower() in ("v", "clip", "粘贴", "剪贴板"):
        dirs = [x for x in clipboard_files() if Path(x).is_dir()]
        if not dirs:
            print("  [!] 剪贴板里没有文件夹。先选中工程文件夹按 Ctrl+C，再回来按 v。")
            return None
        raw = dirs[0]
        print("  用剪贴板里的：%s" % raw)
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
    print("【2/3】选择功能")
    print()
    print("── 主流程（按顺序 1 → 5 做完课设）──")
    print(" 1) 从题目 Word 一键算参（生成 case json + 大/小方式改值 JSON）")
    print(" 2) 智能重命名（交流线 / 变压器 / 发电机 / 负荷，含方向翻转）")
    print(" 3) 一键灌入参数并生成大/小方式潮流作业（方案 1 + 作业_1 + 作业_2）")
    print(" 4) 一键写入计算作业（N-1 / N-2 / 国标短路 / 暂态故障）")
    print(" 5) 整理单线图标签位置（截图美化，防压图标 / 字叠字）")
    print(" 6) 单独导入 JSON 改数值（大方式 / 小方式，单次微调）")
    print("── 单表查看与编辑（高级）──")
    for i, name in enumerate(ORDER, 7):
        spec = core.TABLES[name]
        f = db / (spec["file"] + ".MYD")
        if f.exists():
            n = len(f.read_bytes()) // core.Table(name).rec_len
            info = "%d 条" % n
        else:
            info = "本工程没有"
        print("%2d) %-10s %-8s %s" % (i, name, spec["cn"], info))
    print(" 12) 重新选工程")
    print("  0) 退出")
    print()
    sel = ask_num("请选择 [0-12]：", list(range(0, 13)),
                  "输入 1 = Word 算参，3 = 生成潮流作业，7 = 母线表")
    if sel == "0":
        return None, None
    if sel == "12":
        return "back", None
    if sel == "1":
        docx_flow(db)
        return "again", None
    if sel == "2":
        smart_rename(db)
        return "again", None
    if sel == "3":
        lf_jobs_flow(db)
        return "again", None
    if sel == "4":
        jobs_flow(db)
        return "again", None
    if sel == "5":
        layout_flow(db)
        return "again", None
    if sel == "6":
        import_json_flow(db)
        return "again", None
    name = ORDER[int(sel) - 7]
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
        return p.read_text(encoding="utf-8-sig")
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
        print("\n  提示：这是一份包含多种元件的总 JSON 时，用 6 → 2 先挑类型"
              "（会自动筛出该类），")
        print("        或 6 → 1 自动分派整份写入。本页只接受单表 JSON。")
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
    if t.name == "acline":
        ok, bad = core.bus_names_ready(db)
        if not ok:
            print("  [x] 母线名还没统一成 Bus1..BusN：%s%s"
                  % ("、".join(bad[:6]), " 等" if len(bad) > 6 else ""))
            print("      请先做「母线重命名」（本菜单 5 或 3.4），再回来改名：")
            print("      母线名带 * 时无法判断编号，硬猜会把 L 名字算错。")
            pause()
            return
        args.normalize_direction = ask_yes(
            "  顺带统一方向为 I小→J大，并规范回路号 ID_No（_1=0 / _2=1）", default=True)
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
    # 母线先读：交流线/主变的名字规则都依赖 Bus1..BusN
    buses, bus_total, bus_copies = [], 0, []
    if (db / (core.TABLES["bus"]["file"] + ".MYD")).exists():
        try:
            buses, _ = core.Table("bus").read(db)
            bus_total = len(buses)
            bus_copies = [r["Bus_Name"] for r in buses if "*" in r["Bus_Name"]]
        except SystemExit:
            pass
    bus_ready = all(core._bus_num_strict(r["Bus_Name"]) for r in buses) if buses else True

    info = {}
    for name in ("acline", "t2w", "generat", "load"):
        if not (db / (core.TABLES[name]["file"] + ".MYD")).exists():
            continue
        try:
            recs, _ = core.Table(name).read(db)
        except SystemExit:
            continue
        if name == "acline":
            plan, _ = (core.plan_acline_names(recs, normalize=True) if bus_ready else ([], []))
        elif name == "t2w":
            kv = {r["Bus_Name"]: r["Base_kV"] for r in buses}
            plan, _ = core.plan_t2w_names(recs, kv)
        elif name == "generat":
            plan, _ = core.plan_generat_names(recs)      # 与 autoname 同一套规则
        else:
            plan, _ = core.plan_unit_names(recs, "LD")
        if name == "acline" and bus_ready:
            need = [p for p in plan if p["old"] != p["new"] or p.get("rev")
                    or p["rec"]["ID_No"] != p["new_idno"]]
        else:
            need = [p for p in plan if p["old"] != p["new"]]
        info[name] = (len(recs), len(need), need)

    if not info and not bus_total:
        print("  这个工程没有可重命名的元件。")
        pause()
        return
    for name, (total, need, lst) in info.items():
        sample = "、".join(p["old"] for p in lst[:4]) or "无"
        if name == "acline" and not bus_ready:
            print("  %-10s 共 %2d 条，母线未统一，暂不检查（先做第 5 项）"
                  % (core.TABLES[name]["cn"], total))
            continue
        what = "条名字/方向/回路号待规范" if name == "acline" else "条名字不规范"
        print("  %-10s 共 %2d 条，%2d %s（如 %s）"
              % (core.TABLES[name]["cn"], total, need, what, sample))
    print("  %-10s 共 %2d 条，%2d 条是复制体（名字带 *，如 %s）"
          % ("母线", bus_total, len(bus_copies),
             "、".join(bus_copies[:4]) if bus_copies else "无"))
    print()
    if not bus_ready:
        print("  [!] 母线名里还有 %d 条带 *：%s%s"
              % (len(bus_copies), "、".join(bus_copies[:4]),
                 " 等" if len(bus_copies) > 4 else ""))
        print("      交流线/主变的编号都按母线名算，请先做 5) 统一成 Bus1..BusN。")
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
    todo = [n for n in names
            if (n in info and info[n][1] > 0) or (n == "acline" and not bus_ready)]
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


def classify_json_names(db, data):
    """{名字: 字段} → ({表名: [名字...]}, 未识别名字)。同名跨表按字段判断归属。"""
    tables = {}
    for name in ORDER:
        tt = core.Table(name)
        if not (db / (tt.spec["file"] + ".MYD")).exists():
            continue
        try:
            recs, _ = tt.read(db)
        except SystemExit:
            continue
        tables[name] = (tt, {r[tt.key[0]] for r in recs})
    groups, unknown = {}, []
    for key, fields in data.items():
        key = str(key).strip()
        hits = [tn for tn, (_tt, names) in tables.items() if key in names]
        if len(hits) > 1 and isinstance(fields, dict):
            cand = []
            for tn in hits:
                tt = tables[tn][0]
                if any(_map_field(tt, str(f)) in tt.write for f in fields):
                    cand.append(tn)
            if len(cand) == 1:
                hits = cand
        if len(hits) != 1:
            unknown.append(key)
            continue
        groups.setdefault(hits[0], []).append(key)
    return groups, unknown


def write_multi(db, jobs):
    """一次停服务，全表预检后逐表备份写入并回读校验。"""
    total = sum(len(c) for _t, c, _e in jobs)
    # 全部参与表先做结构长度闸门，绝不只检 jobs[0]
    bad_tables = [(core.TABLES[tt.name]["cn"], getattr(tt, "len_bad", 0))
                  for tt, _c, _e in jobs if getattr(tt, "len_bad", 0)]
    if bad_tables:
        print("\n  [x] 以下数据表结构长度异常，整批拒绝写入：")
        for cn, rem in bad_tables:
            print("      - %s（尾部多出 %d 字节）" % (cn, rem))
        pause()
        return
    pr = core.psasp_running()
    if pr is not False:
        print("\n  [x] %s" % ("PSASP 还开着，请先关闭软件。" if pr is True
                              else "无法确认 PSASP 是否已关闭（tasklist 失败），安全起见拒绝写入。"))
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
    finally:
        if stop or core.db_port_open() is not True:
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
        text = f.read_text(encoding="utf-8-sig")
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

    groups, unknown = classify_json_names(db, data)
    counts = {tn: len(keys) for tn, keys in groups.items()}
    print()
    print("  这个 JSON 里有哪些元件？")
    for i, name in enumerate(ORDER, 1):
        mark = "（%d 条）" % counts[name] if counts.get(name) else ""
        print("    %d) %s  %s" % (i, core.TABLES[name]["cn"], mark))
    sel3 = ask_num("请选择 [1-5]：", [1, 2, 3, 4, 5], "输入 2 = 只导入交流线")
    name = ORDER[int(sel3) - 1]
    cn = core.TABLES[name]["cn"]
    if not (db / (core.TABLES[name]["file"] + ".MYD")).exists():
        print("\n  [!] 这个工程里没有「%s」表。" % cn)
        pause()
        return
    picked_keys = groups.get(name, [])
    if not picked_keys:
        print("\n  [x] 这个文件里没有「%s」的条目。" % cn)
        if counts:
            print("      文件组成为：%s"
                  % "、".join("%s %d 条" % (core.TABLES[tn]["cn"], n)
                              for tn, n in counts.items()))
            print("      → 想整份写入：回上一步选 1) 自动分派")
            print("      → 想写别的类型：重新选对应的编号")
        else:
            print("      文件里的名字在本工程里一个都找不到（工程选错了？）")
        if unknown:
            print("      另有 %d 个名字无法归类：%s"
                  % (len(unknown), "、".join(unknown[:6])))
        pause()
        return
    picked = {k: data[k] for k in picked_keys}
    skipped = sum(n for tn, n in counts.items() if tn != name) + len(unknown)
    if skipped:
        print("\n  [i] 只导入 %d 条「%s」；文件里另有 %d 条其它元件/未识别名字，已忽略。"
              % (len(picked), cn, skipped))
    apply_json(db, core.Table(name), json.dumps(picked, ensure_ascii=False, indent=2),
               label=label)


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


def _list_cases():
    """找 cases/*.json：程序目录优先，其次当前工作目录。"""
    out = []
    for base in (core.app_dir(), Path.cwd()):
        d = base / "cases"
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*.json")):
            if f not in out:
                out.append(f)
    return out


def _pick_json_file(title, keyword, exclude=None):
    """从 JSON 目录里挑一个文件名含关键字的 JSON（大方式 / 小方式）。"""
    files = [f for f in list_json_files() if keyword in f.name and f != exclude]
    if not files:
        print("\n  [x] 没找到文件名含「%s」的 JSON。" % keyword)
        print("      先用菜单 1) 从题目 Word 一键算参生成；文件目录：%s" % JSON_DIR)
        return None
    print("\n  可用%s文件：" % title)
    for i, f in enumerate(files, 1):
        try:
            rel = f.relative_to(JSON_DIR)
        except ValueError:
            rel = f.name
        print("    %d) %s" % (i, rel))
    print("    0) 返回")
    sel = ask_num("  请选择：", [0] + list(range(1, len(files) + 1)),
                  "输入 1 = 第一个文件")
    if sel == "0":
        return None
    return files[int(sel) - 1]


def lf_jobs_flow(db):
    """一键：大方式写入 BASIC → 生成 方案1 + 作业_1(大) + 作业_2(小) 与独立快照。"""
    cls()
    print("【一键灌入参数 + 生成大/小方式潮流作业】")
    print()
    if lf_mod is None:
        print("  [x] 找不到 psasp_lf_jobs 模块，这个功能不可用。")
        pause()
        return
    print("  目标工程：%s" % db)
    print("  ① 大方式改值先写入 BASIC（母线 / 线路 / 变压器 / 发电机 / 负荷）")
    print("  ② 生成 方案 1 + 作业_1（大方式）+ 作业_2（小方式），各自独立快照 ls_*_1 / ls_*_2")
    print("  ③ myisamchk -r 重建索引 + -e -s 校验")
    big = _pick_json_file("大方式", "大方式")
    if not big:
        pause()
        return
    small = _pick_json_file("小方式", "小方式", exclude=big)
    if not small:
        pause()
        return

    try:
        data = json.loads(big.read_text(encoding="utf-8-sig"))
    except Exception as e:
        print("\n  [x] 大方式 JSON 解析失败：%s" % e)
        pause()
        return
    if not isinstance(data, dict) or not data:
        print("\n  [x] 大方式 JSON 最外层要是对象 {\"名字\": {\"字段\": 值}}")
        pause()
        return

    jobs, unknown, ambiguous = build_json_jobs(db, data)
    jobs = [j for j in jobs if j[1]]
    errs = [(tt, e) for tt, _c, e in jobs if e]
    if unknown or ambiguous or errs:
        print("\n  [x] 大方式 JSON 有对不上的条目，整批不写（防止写错元件）：")
        for k in unknown[:10]:
            print("      库里没有：%s" % k)
        for k, hits in ambiguous[:5]:
            print("      同名跨表分不清：%s（%s）" % (k, "、".join(core.TABLES[h]["cn"] for h in hits)))
        for tt, e in errs[:5]:
            print("      %s：%s" % (core.TABLES[tt.name]["cn"], "；".join(e[:3])))
        pause()
        return

    total = sum(len(c) for _tt, c, _e in jobs)
    print("\n  大方式写入 BASIC（%d 处改动）：" % total)
    if jobs:
        for tt, changes, _e in jobs:
            sample = "、".join(sorted({c["key"][0] for c in changes})[:4])
            print("    %-8s %3d 处（如 %s）" % (core.TABLES[tt.name]["cn"], len(changes), sample))
    else:
        print("    BASIC 的值已经和这份 JSON 一致，不需要改动。")
    print("\n  将生成：方案 1、作业_1（大方式）、作业_2（小方式），两套独立快照。")
    print("  写入前需要关闭 PSASP、停 MySQL 服务（写完自动起回来）。")

    if not ask_yes("\n  按上面的计划写入 BASIC 并生成作业", default=True):
        print("  已取消。")
        pause()
        return
    pr = core.psasp_running()
    if pr is not False:
        print("\n  [x] %s" % ("PSASP 还开着，请先关闭软件再写入。" if pr is True
                              else "无法确认 PSASP 是否已关闭（tasklist 失败），安全起见拒绝写入。"))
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

    print()
    try:
        guard_t = jobs[0][0] if jobs else core.Table("generat")
        if not core.guard_write(False, stop, db, guard_t):
            print("\n  [x] 环境检查未通过，未写盘。")
            pause()
            return
        for tt, changes, _e in jobs:
            bak = core.backup(db, tt, "before_lf_basic_%s" % tt.name)
            core.write_changes(db, tt, changes)
            recs2, _ = tt.read(db)
            idx = {tuple(r[k] for k in tt.key): r for r in recs2}
            bad = [c for c in changes
                   if tt.fmt(c["field"], idx[c["key"]][c["field"]]) != c["new_s"]]
            if bad:
                print("  [x] BASIC·%s 有 %d 处校验不符，请 restore %s"
                      % (core.TABLES[tt.name]["cn"], len(bad), bak))
                pause()
                return
            print("  [√] BASIC·%s：%d 处已写入" % (core.TABLES[tt.name]["cn"], len(changes)))

        rc = lf_mod.run_lf_jobs(str(db), big_json=str(big), small_json=str(small),
                                write=True, force=False,
                                myisamchk_exe=core._myisamchk(), port=core.CFG["port"],
                                backup_root=str(core.app_dir() / "backups"))
        if rc:
            print("\n  [x] 潮流作业生成失败（返回码 %d），请按上面的提示处理。" % rc)
        else:
            print("\n  [√] 方案 1 + 作业_1 + 作业_2 已生成。")
            print("      打开 PSASP 后直接点「计算」连跑大/小方式（不要点“刷新”）。")
    except SystemExit:
        print("\n  [x] 写入被中止。")
    finally:
        if stop or core.db_port_open() is not True:
            print("  [*] 正在启动数据库服务 ...")
            if core.service_start():
                print("  [√] 服务已启动，可以直接打开 PSASP。")
            else:
                print("  [!] 服务没起来，请手动执行：net start %s" % core.CFG["service"])
    pause()


def jobs_flow(db):
    """一键写入 N-1 / N-2 / 国标三相短路 / 暂态稳定故障作业。"""
    cls()
    print("【一键写入计算作业】")
    print()
    if jobs_mod is None:
        print("  [x] 找不到 psasp_jobs 模块，这个功能不可用。")
        pause()
        return
    print("  目标工程：%s" % db)
    print("  将写入：静态安全 N-1 / N-2、三相短路（国标 GB/T 15544, C=1.1）、暂态稳定故障序列")
    print("  和改数据一样：需要关闭 PSASP、停 MySQL 服务。")
    print()
    # 选择基准大方式潮流作业（不再写死 作业_1，兼容 大方式 等自定义名）
    lf_names = jobs_mod.list_lf_jobs(db)
    if not lf_names:
        print("  [x] 工程里还没有已创建的潮流作业（lf_case 为空），请先在 PSASP 里算完大方式潮流。")
        pause()
        return
    if len(lf_names) == 1:
        lf_job = lf_names[0]
        print("  基准潮流：%s（工程内唯一潮流作业，已自动选用）\n" % lf_job)
    else:
        print("  检测到工程内有多个潮流作业，请选择基准大方式潮流：")
        for idx_lf, nm in enumerate(lf_names, 1):
            print("    %d) %s" % (idx_lf, nm))
        lf_sel = ask_num("  请选择基准潮流编号（0 返回）：",
                         [0] + list(range(1, len(lf_names) + 1)),
                         "输入 1 = %s" % lf_names[0])
        if lf_sel == "0":
            return
        lf_job = lf_names[int(lf_sel) - 1]
        print()

    cases = _list_cases()
    shown = cases[:8]
    for i, f in enumerate(shown, 1):
        print("  %d) %s" % (i, f.name))
    print("  8) 手动输入故障参数（线路 / K% / 时长 / 故障段）")
    print("  0) 返回")
    opts = [0, 8] + list(range(1, len(shown) + 1))
    sel = ask_num("\n请选择：", opts, "输入 1 = 第一个题目 JSON，8 = 手输参数")
    if sel == "0":
        return

    kw = dict(case=None, lf_job=lf_job, fault_line=None, fault_pct=None, duration=None, faults=None,
              myisamchk_exe=core._myisamchk(), port=core.CFG["port"])
    if sel == "8":
        print("\n  直接回车 = 用默认值（不提供故障线路则只写 N-1/N-2 和短路）。")
        line = input("  故障线路名（如 L36_1）：").strip()
        pct = input("  故障位置 K%（默认 50）：").strip()
        dur = input("  仿真总时长 s（默认 10）：").strip()
        flt = input("  故障段（如 2.0-2.2:ABG,2.8-10.0:OPEN，可空）：").strip()
        kw.update(fault_line=line or None,
                  fault_pct=int(pct) if pct.isdigit() else None,
                  duration=float(dur) if dur.replace(".", "", 1).isdigit() else None,
                  faults=flt or None)
    else:
        kw["case"] = str(shown[int(sel) - 1])
        print("\n  题目文件：%s" % kw["case"])

    try:
        rc = jobs_mod.run_jobs(db, write=False, **kw)
    except Exception as e:
        print("\n  [x] 预演失败：%s" % e)
        pause()
        return
    if rc:
        print("\n  [x] 预演中断（返回码 %d），请按上面的提示处理。" % rc)
        pause()
        return

    if not ask_yes("\n  按上面的清单写入这些作业", default=True):
        print("  已取消。")
        pause()
        return
    pr = core.psasp_running()
    if pr is not False:
        print("\n  [x] %s" % ("PSASP 还开着，请先关闭软件再写入。" if pr is True
                              else "无法确认 PSASP 是否已关闭（tasklist 失败），安全起见拒绝写入。"))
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

    print()
    try:
        if not core.guard_write(False, stop, db, None):
            pause()
            return
        rc = jobs_mod.run_jobs(db, write=True, quiet=True, **kw)
        if rc:
            print("\n  [x] 写入失败（返回码 %d），请按上面的提示处理。" % rc)
        else:
            print("\n  [√] 作业写入完成。")
    except SystemExit:
        print("\n  [x] 写入被中止。")
    finally:
        if stop or core.db_port_open() is not True:
            print("  [*] 正在启动数据库服务 ...")
            if core.service_start():
                print("  [√] 服务已启动，可以直接打开 PSASP。")
            else:
                print("  [!] 服务没起来，请手动执行：net start %s" % core.CFG["service"])
    pause()


# --------------------------------------------------------------------------
# 文件路径输入（管理员窗口不支持拖放，这里给几条能走通的路）
# --------------------------------------------------------------------------
_STATE_FILE = JSON_DIR / "菜单状态.json"
_SKIP_DIRS = {"$recycle.bin", "system volume information", ".git", "node_modules",
              "__pycache__", "build", "dist", "backups", "templates", ".idea", ".vscode"}


def _state_load():
    try:
        d = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _state_save(**kw):
    d = _state_load()
    d.update(kw)
    try:
        _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def clipboard_files():
    """读剪贴板里的文件路径：资源管理器 Ctrl+C，或右键「复制文件地址」。

    管理员窗口拖不进文件（UIPI 隔离），但剪贴板是共享的，所以这条路永远走得通。
    """
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        u32, sh32, k32 = ctypes.windll.user32, ctypes.windll.shell32, ctypes.windll.kernel32
        u32.GetClipboardData.restype = wintypes.HANDLE
        u32.GetClipboardData.argtypes = [wintypes.UINT]
        sh32.DragQueryFileW.restype = wintypes.UINT
        sh32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [wintypes.HANDLE]
        k32.GlobalUnlock.argtypes = [wintypes.HANDLE]
        if not u32.OpenClipboard(None):
            return []
        try:
            out = []
            h = u32.GetClipboardData(15)          # CF_HDROP：复制的文件
            if h:
                buf = ctypes.create_unicode_buffer(32768)
                for i in range(sh32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)):
                    if sh32.DragQueryFileW(h, i, buf, 32768):
                        out.append(buf.value)
            if not out:
                h = u32.GetClipboardData(13)      # CF_UNICODETEXT：复制文件地址
                if h:
                    ptr = k32.GlobalLock(h)
                    if ptr:
                        try:
                            text = ctypes.wstring_at(ptr)
                        finally:
                            k32.GlobalUnlock(h)
                        for line in text.splitlines():
                            s = line.strip().strip('"').strip("'")
                            if s and Path(s).exists():
                                out.append(s)
            return out
        finally:
            u32.CloseClipboard()
    except Exception:
        return []


def _disp_w(s):
    return sum(2 if ord(c) > 127 else 1 for c in s)


def _fit(s, width):
    """按显示宽度截断（中文占 2 格）。"""
    if _disp_w(s) <= width:
        return s + " " * (width - _disp_w(s))
    cut, w = "", 0
    for ch in s:
        cw = 2 if ord(ch) > 127 else 1
        if w + cw > width - 1:
            break
        cut += ch
        w += cw
    return cut + "…" + " " * max(0, width - w - 1)


def scan_files(dirs, exts=(".docx",), limit=15):
    """dirs = [(目录, 搜索深度)]；返回 [(Path, mtime)]，按修改时间倒序。"""
    seen, found = set(), []
    exts = tuple(e.lower() for e in exts)
    for base, depth in dirs:
        try:
            base = Path(base)
            if not base.is_dir():
                continue
            base = base.resolve()
        except OSError:
            continue
        root_len = len(base.parts)
        for root, subs, files in os.walk(str(base)):
            if len(Path(root).parts) - root_len >= depth:
                subs[:] = []
            subs[:] = [s for s in subs
                       if not s.startswith(".") and s.lower() not in _SKIP_DIRS]
            for fn in files:
                low = fn.lower()
                if low.startswith("~$") or not low.endswith(exts):
                    continue
                p = Path(root) / fn
                key = str(p).lower()
                if key in seen:
                    continue
                seen.add(key)
                try:
                    found.append((p, p.stat().st_mtime))
                except OSError:
                    pass
    found.sort(key=lambda x: -x[1])
    return found[:limit]


def choose_from_files(files, what="文件"):
    print("\n  找到 %d 个 %s：" % (len(files), what))
    for i, (p, mt) in enumerate(files, 1):
        print("   %2d) %s %s  %s" % (i, _fit(p.name, 38),
                                    time.strftime("%m-%d %H:%M", time.localtime(mt)),
                                    p.parent))
    print("    0) 都不对，我重新输路径")
    print()
    sel = ask_num("  选哪个 [0-%d]：" % len(files), list(range(0, len(files) + 1)),
                  "输入 1 或 2，0 返回")
    if sel == "0":
        return None
    return files[int(sel) - 1][0]


def _candidate_dirs(db=None, last=None):
    home = Path(os.path.expanduser("~"))
    cands = []
    if last:
        cands.append((Path(last), 2))
    if db:
        cands.append((Path(db).parent, 2))
    cands += [(Path.cwd(), 2), (core.app_dir(), 2), (JSON_DIR / "cases", 1)]
    for n in ("Desktop", "Downloads", "Documents"):
        cands.append((home / n, 1))
    for n in ("Desktop", "Documents", "下载", "桌面"):
        cands.append((home / "OneDrive" / n, 2))
    uniq, seen = [], set()
    for d, dep in cands:
        try:
            if not Path(d).is_dir():
                continue
            k = str(Path(d).resolve()).lower()
        except OSError:
            continue
        if k in seen:
            continue
        seen.add(k)
        uniq.append((Path(d), dep))
    return uniq


def ask_docx_path(db=None):
    """拿一个 .docx 路径：回车自动找 / 粘贴 / v 读剪贴板 / 输目录再挑。返回 Path 或 None。"""
    last = _state_load().get("last_docx_dir")
    print("  管理员窗口拖不进文件（Windows 的权限隔离，不是程序坏了），用下面任一种：")
    print("    ① 资源管理器里选中 Word → Ctrl+C → 回到这里按 v（或直接 Ctrl+V 粘贴路径）")
    print("    ② 什么都不输，直接回车 → 自动在 工程目录 / 桌面 / 下载 / 文档 里找")
    print("    ③ 把 .docx 直接拖到 psasp-menu.exe 的图标上（这个能用）")
    print()
    while True:
        try:
            raw = input("  路径（回车=自动找，v=用剪贴板，q=取消）：").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        low = raw.strip().strip('"').strip("'")
        if low.lower() in ("q", "quit", "exit", "取消"):
            return None
        if low.lower() in ("v", "clip", "clipboard", "粘贴", "剪贴板"):
            hits = [x for x in clipboard_files() if Path(x).suffix.lower() in (".docx", ".doc")]
            if not hits:
                others = clipboard_files()
                if others:
                    print("  [!] 剪贴板里没有 .docx，只有：%s"
                          % "、".join(Path(x).name for x in others[:3]))
                else:
                    print("  [!] 剪贴板是空的。先在资源管理器里选中 Word 文件按 Ctrl+C，再回来按 v。")
                continue
            p = Path(hits[0])
            print("  用剪贴板里的：%s" % p)
            _state_save(last_docx_dir=str(p.parent))
            return p
        if not raw:
            found = scan_files(_candidate_dirs(db, last), (".docx",))
            if not found:
                print("  [!] 这些位置都没找到 .docx：")
                for d, _ in _candidate_dirs(db, last)[:6]:
                    print("      %s" % d)
                print("      直接把完整路径粘进来，或把文件拖到 psasp-menu.exe 上。")
                continue
            if len(found) == 1:
                print("  只找到 1 个：%s" % found[0][0])
                p = found[0][0]
            else:
                p = choose_from_files(found, "Word 文档")
                if not p:
                    continue
            _state_save(last_docx_dir=str(p.parent))
            return p
        p = Path(os.path.expandvars(low)).expanduser()
        if p.is_dir():
            found = scan_files([(p, 3)], (".docx",))
            if not found:
                print("  [!] 这个目录（含 3 层子目录）里没有 .docx：%s" % p)
                continue
            p = choose_from_files(found, "Word 文档") if len(found) > 1 else found[0][0]
            if not p:
                continue
            _state_save(last_docx_dir=str(p.parent))
            return p
        if not p.exists():
            alt = [Path(last) / low] if last else []
            alt += [Path.cwd() / low, core.app_dir() / low]
            hit = next((a for a in alt if a.is_file()), None)
            if hit:
                p = hit
            else:
                print("  [x] 找不到：%s" % p)
                print("      小技巧：资源管理器的地址栏可以直接复制完整路径。")
                continue
        if p.suffix.lower() != ".docx":
            print("  [!] 不是 .docx：%s" % p.name)
            if not ask_yes("  仍然尝试解析", default=False):
                continue
        _state_save(last_docx_dir=str(p.parent))
        return p


def docx_flow(db=None, initial=None):
    """从题目 Word 提取参数 → 手补线路长度 → 算参 → 生成 case json 与改值 JSON。"""
    cls()
    print("【从题目 Word 一键算参】")
    print()
    if d2j is None or calc_mod is None or getattr(d2j, "docx", None) is None:
        print("  [x] 缺少 python-docx 或算参模块，请先运行: pip install python-docx")
        pause()
        return
    if initial is not None:
        p = Path(initial)
        print("  题目文件：%s" % p)
    else:
        p = ask_docx_path(db)
        if not p:
            print("  已取消。")
            return
    if not p.is_file():
        print("  [x] 文件不存在：%s" % p)
        pause()
        return
    if p.suffix.lower() == ".doc":
        print("  [x] 不支持旧版 .doc 格式，请先在 Word / WPS 中「另存为 .docx」后再导入。")
        pause()
        return

    print("\n  正在解析 %s ..." % p.name)
    try:
        cfg, fault_bus, fault_pct = d2j.parse_docx(p)
    except Exception as e:
        print("  [x] 解析失败：%s" % e)
        pause()
        return
    units = cfg.get("generators", {}).get("units", [])
    loads = cfg.get("loads", {}).get("items", [])
    print("  题号 %s：机组 %d 台，负荷 %d 个" % (cfg.get("case_id"), len(units), len(loads)))
    if cfg.get("_defaults"):
        print("  [!] 以下字段在 Word 中未匹配到，已使用默认值（请务必核对生成的 JSON）：")
        print("      %s" % "，".join(cfg["_defaults"]))
    if cfg.get("_tap_unknown"):
        try:
            d2j.ask_tap_pct(cfg)
        except (EOFError, KeyboardInterrupt):
            print("\n  已取消。")
            pause()
            return
    if not units or not loads:
        print("  [!] 没识别到机组/负荷，题目格式可能不匹配（仍可继续，但请核对生成的 JSON）")

    try:
        img = d2j.extract_first_image(p, cfg.get("case_id"))
        if img:
            os.startfile(str(img))
            print("  已弹出拓扑图：%s" % img)
        else:
            print("  [!] 文档里没找到图片，请自行对照")
    except Exception as e:
        print("  [!] 没能弹出拓扑图：%s" % e)

    try:
        cors = d2j.prompt_corridors(fault_bus, fault_pct)
    except (EOFError, KeyboardInterrupt):
        print("\n  已取消。")
        pause()
        return
    if not cors:
        print("  [!] 没有输入线路，已取消。")
        pause()
        return
    cfg["corridors"] = cors

    cases_dir = core.app_dir() / "cases"
    try:
        cases_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = cases_dir / ("case_%s.json" % (cfg.get("case_id") or "CUSTOM"))
        if cfg_path.exists():
            if not ask_yes("  [!] %s 已存在，确认覆盖" % cfg_path.name, default=True):
                print("  已取消。")
                pause()
                return
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        print("  [x] 写不了题目配置：%s" % e)
        pause()
        return
    print("\n  [√] 题目配置已保存：%s" % cfg_path)

    out_dir = core.app_dir() / "output" / (cfg.get("case_id") or "CUSTOM")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        print("  正在计算标幺值并导出 ...")
        res = calc_mod.compute_all(cfg)
        calc_mod.export_csvs(res, out_dir)
        big, small = calc_mod.export_menu_jsons(cfg, res, out_dir)
        md = calc_mod.write_markdown_report(cfg, res, out_dir)
    except Exception as e:
        print("  [x] 计算失败：%s" % e)
        pause()
        return
    try:
        calc_mod.write_batch_scripts(out_dir, "psasp-data.exe")
    except Exception:
        pass
    png = None
    try:
        png = calc_mod.draw_blueprint(cfg, res, out_dir)
    except Exception as e:
        print("  [i] 跳过建模参考图（未装 matplotlib 或绘制失败）：%s" % e)

    print("\n  [√] 算参完成，输出目录：%s" % out_dir)
    print("      大方式改值：%s" % Path(big).name)
    print("      小方式改值：%s" % Path(small).name)
    print("      参数总表  ：%s" % Path(md).name)
    if png:
        print("      建模蓝图  ：%s" % Path(png).name)
    print("\n  下一步：回到菜单用 3) 一键灌入参数并生成潮流作业（单表微调用 6) 导入 JSON）。")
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

    # 把 .docx 拖到 exe 图标上时，Explorer 会把路径当参数传进来，这里直接算参
    pre = None
    for a in sys.argv[1:]:
        s = str(a).strip().strip('"')
        if s.lower().endswith((".docx", ".doc")) and Path(s).is_file():
            pre = s
            break
    if pre:
        sys.argv = [sys.argv[0]]
        docx_flow(None, initial=pre)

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
