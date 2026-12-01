#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PSASP7 单线图（SLG_1.slg）图元标签智能整理工具（只改标签坐标，不改记录长度/连接/数据库）。

已验证版本：psasp70-1.0.6（00_Grid / 0g / A1eg / A1_Grid / SLG_2 / B1_1）
核心机制：
  - 每个图元是一条连续定长记录：Bus(637B), Gen(628B), Load(850B), ACLine(1294B), Trans2W(1294B)。
  - 记录内含 N 个 222 字节子标签块，其中 L[0] 为图元名称（64B GBK），L[1..N-1] 为电压/挡位/潮流标注。
  - 每个子标签文本起点 t0 = rec_start + g_off + k * 222：
      t0 - 4        : uint32 vis (1=显示, 0=隐藏)
      t0 + 0..64    : char[64] GBK 文本
      t0 + 64..72   : uint16 w1, h1, w2, h2（像素包围盒）
      t0 + 78..86   : int32 dx, dy（相对图元中心 sym 的偏移）
      t0 + 113..121 : int32 abs_x, abs_y（画布绝对坐标，恒等于 sym + (dx, dy)）
  - 写盘时同步更新 (dx, dy) 与 (abs_x, abs_y)，并修复因旧版 128B 改名导致的 w/h=0 问题。
"""

from __future__ import annotations

import argparse
import ctypes
import math
import os
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HEADER_SIZE = 3746
FOOTER_SIZE = 36
COUNTS_OFFSET = 3466

# (slot, type_id, en_name, cn_name, rec_len, extra, g_off, n_lbl, sym_off, rot_off, sym_id)
TYPE_SPECS = [
    (0, 1, "Bus",     "母线",       637,  1, 166, 2, 41, 10, None),
    (1, 2, "Gen",     "发电机",     628,  0, 157, 2, 40,  9, 0x0012),
    (2, 3, "Load",    "负荷",       850,  0, 157, 3, 40,  9, 0x0006),
    (3, 4, "ACLine",  "交流线",    1294,  0, 157, 5, 40,  9, 0x0004),
    (5, 6, "Trans2W", "双绕组变",  1294,  0, 157, 5, 40,  9, 0x000A),
]


@dataclass
class LabelBlock:
    elem_name: str
    elem_type: str
    type_id: int
    k: int
    t0: int
    vis: int
    text: str
    w: int
    h: int
    orig_w: int
    orig_h: int
    dx: int
    dy: int
    abs_x: int
    abs_y: int
    sx: int
    sy: int
    rot: int
    ori: int
    bus_len: int
    new_dx: int = 0
    new_dy: int = 0

    def __post_init__(self) -> None:
        self.new_dx = self.dx
        self.new_dy = self.dy

    def box(self, dx: int | None = None, dy: int | None = None, pad: int = 0) -> tuple[int, int, int, int]:
        use_dx = self.new_dx if dx is None else dx
        use_dy = self.new_dy if dy is None else dy
        ax = self.sx + use_dx
        ay = self.sy + use_dy
        return (ax - pad, ay - pad, ax + self.w + pad, ay + self.h + pad)


@dataclass
class ElementRecord:
    type_id: int
    type_name: str
    cn_name: str
    rec_start: int
    rec_len: int
    name: str
    sx: int
    sy: int
    rot: int
    ori: int
    bus_len: int
    db_id: int
    sym_box: tuple[int, int, int, int]
    labels: list[LabelBlock] = field(default_factory=list)


@dataclass
class ParsedSLG:
    path: Path
    data: bytes
    counts: tuple[int, ...]
    elements: list[ElementRecord]
    wires: list[tuple[tuple[int, int], tuple[int, int]]]
    partial_parse: bool = False


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def dir_writable(d: Path) -> bool:
    probe = d / f".slg_write_probe_{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def relaunch_as_admin() -> bool:
    if is_admin():
        return False
    try:
        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = subprocess.list2cmdline(sys.argv[1:])
        else:
            exe = sys.executable
            params = subprocess.list2cmdline([str(Path(__file__).resolve()), *sys.argv[1:]])
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        return r > 32
    except Exception:
        return False


def psasp_running():
    """三态检测 PSASP.exe：True / False / None(检测失败)。"""
    try:
        res = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq PSASP.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0:
            return None
        return "psasp.exe" in res.stdout.lower()
    except Exception:
        return None


def _reg_get(hive, path: str, name: str):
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


def find_psasp_install_dir() -> Path | None:
    env = os.environ.get("PSASP_HOME")
    if env and Path(env).is_dir():
        return Path(env)
    try:
        import winreg
        for p in (r"SOFTWARE\WOW6432Node\PSASP", r"SOFTWARE\PSASP"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                v = _reg_get(hive, p, "Install_Dir")
                if v and Path(v).is_dir():
                    return Path(v)
    except Exception:
        pass
    for drive in "CDEFGH":
        for sub in (r"Program Files (x86)\PSASP7", r"Program Files\PSASP7", "PSASP7", "PSASP"):
            cand = Path(f"{drive}:\\{sub}")
            if (cand / ".program").is_dir() or (cand / "MYSQL_INSTALL_DIR.TXT").exists():
                return cand
    return None


def discover_projects() -> list[tuple[str, Path]]:
    install = find_psasp_install_dir()
    if not install:
        return []
    prog_dir = install / ".program"
    if not prog_dir.is_dir():
        return []
    res: list[tuple[str, Path]] = []
    for child in sorted(prog_dir.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        slg = child / "slg" / "SLG_1.slg"
        if slg.is_file():
            res.append((child.name, slg))
    return res


def read_gbk_cstr(buf: bytes, off: int, size: int) -> str:
    raw = buf[off : off + size]
    nul = raw.find(b"\x00")
    if nul >= 0:
        raw = raw[:nul]
    return raw.decode("gbk", errors="replace")


def estimate_text_size(text: str) -> tuple[int, int]:
    if not text:
        return (0, 15)
    return (len(text.encode("gbk", errors="replace")) * 6, 15)


def make_symbol_box(type_id: int, sx: int, sy: int, rot: int, ori: int, bus_len: int) -> tuple[int, int, int, int]:
    if type_id == 1:  # Bus (3px 母线 + 约 1px 边距)
        half = max(24, bus_len // 2)
        if ori == 0:
            return (sx - half, sy - 2, sx + half, sy + 2)
        return (sx - 2, sy - half, sx + 2, sy + half)
    if type_id == 2:  # Gen
        return (sx - 16, sy - 16, sx + 16, sy + 16)
    if type_id == 3:  # Load
        return (sx - 12, sy - 10, sx + 12, sy + 10)
    if type_id == 4:  # ACLine
        if rot in (0, 2):
            return (sx - 18, sy - 9, sx + 18, sy + 9)
        return (sx - 9, sy - 18, sx + 9, sy + 18)
    if type_id == 6:  # Trans2W
        if rot in (1, 3):
            return (sx - 15, sy - 24, sx + 15, sy + 24)
        return (sx - 24, sy - 15, sx + 24, sy + 15)
    return (sx - 16, sy - 16, sx + 16, sy + 16)


def parse_slg(slg_path: str | Path, verify_abs_sync: bool = False) -> ParsedSLG:
    path = Path(slg_path)
    data = path.read_bytes()
    if len(data) < HEADER_SIZE + FOOTER_SIZE or not data.startswith(b"psasp70"):
        raise ValueError(f"非有效的 PSASP7 SLG 文件: {path} (size={len(data)}, magic={data[:14]!r})")

    counts = struct.unpack_from("<20H", data, COUNTS_OFFSET)
    pos = HEADER_SIZE
    elements: list[ElementRecord] = []
    partial = False

    for slot, expected_type, en_name, cn_name, rec_len, extra, g_off, n_lbl, sym_off, rot_off, expected_sym in TYPE_SPECS:
        if slot == 5 and counts[4] != 0:
            partial = True
            break
        cnt = counts[slot]
        for _ in range(cnt):
            if pos + rec_len > len(data):
                raise ValueError(f"SLG 文件在偏移 {pos} 处截断（需要 {rec_len} 字节）")
            rec = data[pos : pos + rec_len]

            type_id = struct.unpack_from("<I", rec, extra)[0]
            sym_id = struct.unpack_from("<H", rec, extra + 6)[0]
            mark = rec[extra + 24 : extra + 28]
            uid, db_id, seq_id = struct.unpack_from("<III", rec, extra + 28)
            sx, sy = struct.unpack_from("<ii", rec, sym_off)
            sub_type = rec[extra + 48]

            ori = rec[0] if expected_type == 1 else 0
            bus_len = struct.unpack_from("<H", rec, 7)[0] if expected_type == 1 else 0
            rot = rec[rot_off]

            t_name_off = g_off + (n_lbl - 1) * 222 + 121
            g_name = read_gbk_cstr(rec, g_off, 64)
            t_name = read_gbk_cstr(rec, t_name_off, 128)

            assert type_id == expected_type, f"@{pos}: type_id={type_id} != {expected_type}"
            assert mark == b"\x01\x01\x01\x00", f"@{pos}: mark={mark.hex()} != 01010100"
            assert sub_type == expected_type, f"@{pos}: sub_type={sub_type} != {expected_type}"
            assert g_name == t_name, f"@{pos}: g_name={g_name!r} != t_name={t_name!r}"
            if expected_sym is not None:
                assert sym_id == expected_sym, f"@{pos}: sym_id=0x{sym_id:04x} != 0x{expected_sym:04x}"

            sym_box = make_symbol_box(expected_type, sx, sy, rot, ori, bus_len)
            elem = ElementRecord(
                type_id=expected_type,
                type_name=en_name,
                cn_name=cn_name,
                rec_start=pos,
                rec_len=rec_len,
                name=g_name,
                sx=sx,
                sy=sy,
                rot=rot,
                ori=ori,
                bus_len=bus_len,
                db_id=db_id,
                sym_box=sym_box,
            )

            for k in range(n_lbl):
                t0 = pos + g_off + k * 222
                vis = struct.unpack_from("<I", data, t0 - 4)[0]
                txt = read_gbk_cstr(data, t0, 64)
                w, h = struct.unpack_from("<2H", data, t0 + 64)
                orig_w, orig_h = w, h
                if (w == 0 or h == 0) and txt:
                    est_w, est_h = estimate_text_size(txt)
                    if w == 0:
                        w = est_w
                    if h == 0:
                        h = est_h
                dx, dy = struct.unpack_from("<ii", data, t0 + 78)
                ax, ay = struct.unpack_from("<ii", data, t0 + 113)
                if verify_abs_sync and vis == 1 and txt:
                    assert ax == sx + dx and ay == sy + dy, (
                        f"@{t0}: abs=({ax},{ay}) != sym+dxdy=({sx+dx},{sy+dy})"
                    )
                elem.labels.append(
                    LabelBlock(
                        elem_name=g_name,
                        elem_type=en_name,
                        type_id=expected_type,
                        k=k,
                        t0=t0,
                        vis=vis,
                        text=txt,
                        w=w,
                        h=h,
                        orig_w=orig_w,
                        orig_h=orig_h,
                        dx=dx,
                        dy=dy,
                        abs_x=ax,
                        abs_y=ay,
                        sx=sx,
                        sy=sy,
                        rot=rot,
                        ori=ori,
                        bus_len=bus_len,
                    )
                )
            elements.append(elem)
            pos += rec_len

    wires: list[tuple[tuple[int, int], tuple[int, int]]] = []
    if not partial and counts[4] == 0 and sum(counts[6:19]) == 0:
        n_wire = counts[19]
        p = pos
        parsed_wires: list[tuple[tuple[int, int], tuple[int, int]]] = []
        ok = True
        for _ in range(n_wire):
            if p + 100 > len(data) - FOOTER_SIZE:
                ok = False
                break
            n_seg = data[p + 17]
            rec_w_len = 100 + n_seg * 16
            if p + rec_w_len > len(data) - FOOTER_SIZE:
                ok = False
                break
            for s in range(n_seg):
                x1, y1, x2, y2 = struct.unpack_from("<iiii", data, p + 100 + s * 16)
                if (x1, y1) != (x2, y2):
                    parsed_wires.append(((x1, y1), (x2, y2)))
            p += rec_w_len
        if ok and p == len(data) - FOOTER_SIZE:
            wires = parsed_wires

    return ParsedSLG(path=path, data=data, counts=counts, elements=elements, wires=wires, partial_parse=partial)


def rect_overlap_area(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0
    return (ix2 - ix1) * (iy2 - iy1)


def _shrink_segment(p1: tuple[int, int], p2: tuple[int, int], shrink: float = 2.0) -> tuple[tuple[float, float], tuple[float, float]] | None:
    x1, y1 = p1
    x2, y2 = p2
    dx = x2 - x1
    dy = y2 - y1
    length = math.hypot(dx, dy)
    if length <= 2.0 * shrink + 0.5:
        return None
    ux = dx / length
    uy = dy / length
    return ((x1 + ux * shrink, y1 + uy * shrink), (x2 - ux * shrink, y2 - uy * shrink))


def segment_intersects_rect(p1: tuple[int, int], p2: tuple[int, int], rect: tuple[int, int, int, int]) -> bool:
    shrunk = _shrink_segment(p1, p2, 2.0)
    if shrunk is None:
        return False
    (x1, y1), (x2, y2) = shrunk
    rx1, ry1, rx2, ry2 = rect
    if max(x1, x2) < rx1 or min(x1, x2) > rx2 or max(y1, y2) < ry1 or min(y1, y2) > ry2:
        return False

    # Liang-Barsky clipping
    dx = x2 - x1
    dy = y2 - y1
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x1 - rx1), (dx, rx2 - x1), (-dy, y1 - ry1), (dy, ry2 - y1)):
        if abs(p) < 1e-12:
            if q < 0:
                return False
        else:
            r = q / p
            if p < 0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def label_cost(
    lbl: LabelBlock,
    dx: int,
    dy: int,
    other_label_boxes: list[tuple[int, int, int, int]],
    symbol_boxes: list[tuple[int, int, int, int]],
    wires: list[tuple[tuple[int, int], tuple[int, int]]],
    rank: int = 0,
    anchor: tuple[int, int] | None = None,
) -> tuple[float, int, int, int]:
    lbox_pad = lbl.box(dx, dy, pad=2)
    lbox_raw = lbl.box(dx, dy, pad=0)

    lbl_ov = 0
    for ob in other_label_boxes:
        lbl_ov += rect_overlap_area(lbox_pad, ob)

    sym_ov = 0
    for sb in symbol_boxes:
        sym_ov += rect_overlap_area(lbox_raw, sb)

    wire_hits = 0
    for p1, p2 in wires:
        if segment_intersects_rect(p1, p2, lbox_pad):
            wire_hits += 1

    ax0, ay0 = (dx, dy) if anchor is None else anchor
    dist = math.hypot(dx - ax0, dy - ay0)
    score = 1000.0 * lbl_ov + 500.0 * sym_ov + 120.0 * wire_hits + 0.5 * rank + 0.05 * dist
    return (score, lbl_ov, sym_ov, wire_hits)


def name_candidates(lbl: LabelBlock) -> list[tuple[int, int]]:
    w = max(12, lbl.w)
    tid = lbl.type_id
    if tid == 6:  # Trans2W
        return [
            (-(18 + w), -15), (18, -15), (-(24 + w), -15),
            (-(18 + w), -28), (18, -28), (-(18 + w), 4),
            (18, 4), (-(18 + w), -4), (18, -4),
            (-w // 2, -40), (-w // 2, 26),
        ]
    if tid == 2:  # Gen
        return [
            (-(18 + w), -18), (-(18 + w), -8), (18, -18),
            (18, -8), (-(22 + w), -18), (-(18 + w), 6),
            (18, 6), (-w // 2, -32), (-w // 2, 20),
        ]
    if tid == 3:  # Load
        return [
            (14, -14), (18, -14), (14, -22),
            (-w // 2, -26), (-(14 + w), -20),
            (18, -5), (-(14 + w), 4), (-w // 2, 16),
        ]
    if tid == 4:  # ACLine
        return [
            (-w // 2, -24), (-w // 2, 12), (-(20 + w), -8),
            (20, -8), (-w // 2, -34), (-w // 2, 26),
            (-(20 + w), -22), (20, -22), (-w // 2, -44),
        ]
    if tid == 1:  # Bus
        half = max(24, lbl.bus_len // 2)
        if lbl.ori == 0:
            if lbl.dx > 0:
                return [
                    (half - w - 4, -22), (half - w - 4, 8),
                    (-half + 4, 8), (-half + 4, -22),
                    (-w // 2, 8), (-w // 2, -22),
                    (half + 6, -7), (-half - w - 6, -7),
                ]
            return [
                (-half + 4, 8), (half - w - 4, 8),
                (-half + 4, -22), (half - w - 4, -22),
                (-w // 2, 8), (-w // 2, -22),
                (-half - w - 6, -7), (half + 6, -7),
            ]
        return [
            (8, -half + 4), (-w - 8, -half + 4),
            (8, half - 18), (-w - 8, half - 18),
            (8, -7), (-w - 8, -7),
        ]
    return [(lbl.dx, lbl.dy)]


def value_nudge_candidates(lbl: LabelBlock) -> list[tuple[int, int]]:
    offsets = [
        (0, 0), (0, 16), (0, -16), (16, 0), (-16, 0),
        (0, 24), (0, -24), (24, 0), (-24, 0),
        (16, 16), (-16, 16), (16, -16), (-16, -16),
        (16, -24), (-16, -24), (16, 24), (-16, 24),
        (24, -16), (-24, -16), (24, 16), (-24, 16),
        (0, 34), (0, -34), (36, 0), (-36, 0),
        (24, 24), (-24, 24), (24, -24), (-24, -24),
    ]
    return [(lbl.new_dx + ox, lbl.new_dy + oy) for ox, oy in offsets]


def count_collisions(parsed: ParsedSLG) -> dict[str, int]:
    vis_labels = [l for e in parsed.elements for l in e.labels if l.vis == 1 and l.text and l.w > 0]
    sym_boxes = [e.sym_box for e in parsed.elements]
    lbl_lbl = 0
    lbl_sym = 0
    lbl_wire = 0
    for i, lbl in enumerate(vis_labels):
        other = [vis_labels[j].box(pad=2) for j in range(len(vis_labels)) if j != i]
        _, lov, sov, wh = label_cost(lbl, lbl.new_dx, lbl.new_dy, other, sym_boxes, parsed.wires)
        if lov > 0:
            lbl_lbl += 1
        if sov > 0:
            lbl_sym += 1
        if wh > 0:
            lbl_wire += 1
    return {
        "total_visible": len(vis_labels),
        "label_overlap": lbl_lbl,
        "symbol_overlap": lbl_sym,
        "wire_cross": lbl_wire,
        "any_collision": sum(
            1 for i, lbl in enumerate(vis_labels)
            if sum(label_cost(
                lbl, lbl.new_dx, lbl.new_dy,
                [vis_labels[j].box(pad=2) for j in range(len(vis_labels)) if j != i],
                sym_boxes, parsed.wires,
            )[1:]) > 0
        ),
    }


def optimize_layout(parsed: ParsedSLG, relayout_all: bool = False, names_only: bool = False) -> list[dict]:
    vis_labels = [l for e in parsed.elements for l in e.labels if l.vis == 1 and l.text and l.w > 0]
    sym_boxes = [e.sym_box for e in parsed.elements]
    changes: list[dict] = []

    def other_boxes(target: LabelBlock) -> list[tuple[int, int, int, int]]:
        return [l.box(pad=2) for l in vis_labels if l is not target]

    # Pass 1: L[0] 元件名称标签（按双绕组变 -> 发电机 -> 负荷 -> 交流线 -> 母线优先级）
    priority = {6: 0, 2: 1, 3: 2, 4: 3, 1: 4}
    l0_list = [l for l in vis_labels if l.k == 0]
    l0_list.sort(key=lambda l: (priority.get(l.type_id, 9), l.t0))

    for lbl in l0_list:
        others = other_boxes(lbl)
        cur_score, cur_lov, cur_sov, cur_wh = label_cost(
            lbl, lbl.new_dx, lbl.new_dy, others, sym_boxes, parsed.wires, rank=0, anchor=(lbl.dx, lbl.dy)
        )
        is_zero_default = (lbl.dx == 0 and lbl.dy == 0)
        if is_zero_default or relayout_all:
            cur_bad = (cur_lov > 0 or cur_sov > 0 or cur_wh > 0)
        else:
            # 非 (0,0) 标签默认视为用户/PSASP 已定位：忽略 <=40 px² 的轻微擦边
            cur_bad = (cur_lov > 0 or cur_wh > 0 or cur_sov > 40)
        needs_fix = relayout_all or cur_bad or (is_zero_default and lbl.type_id != 1)
        if not needs_fix:
            continue

        cands = name_candidates(lbl)
        if not (is_zero_default and lbl.type_id != 1):
            # 保留原位置作为 rank=0 选项，仅在候选显著更好时移动
            cands = [(lbl.dx, lbl.dy)] + [c for c in cands if c != (lbl.dx, lbl.dy)]

        best_dx, best_dy = lbl.new_dx, lbl.new_dy
        best_tuple = None
        anchor = cands[0]
        for rank, (cdx, cdy) in enumerate(cands):
            sc, lov, sov, wh = label_cost(
                lbl, cdx, cdy, others, sym_boxes, parsed.wires, rank=rank, anchor=anchor
            )
            if best_tuple is None or sc < best_tuple[0]:
                best_tuple = (sc, lov, sov, wh)
                best_dx, best_dy = cdx, cdy

        if best_tuple is not None and (best_dx != lbl.new_dx or best_dy != lbl.new_dy):
            # 非全图重排模式下，若当前本身零碰撞且不在 (0,0)，不强行搬动
            if relayout_all or cur_bad or is_zero_default:
                lbl.new_dx, lbl.new_dy = best_dx, best_dy

    # Pass 2: k > 0 数值/电压/潮流标签（仅当发生碰撞时才微调，最多 2 轮松弛）
    if not names_only:
        vk_list = [l for l in vis_labels if l.k > 0]
        for _ in range(2):
            moved = False
            for lbl in vk_list:
                others = other_boxes(lbl)
                cur_score, cur_lov, cur_sov, cur_wh = label_cost(
                    lbl, lbl.new_dx, lbl.new_dy, others, sym_boxes, parsed.wires, rank=0, anchor=(lbl.dx, lbl.dy)
                )
                if cur_lov == 0 and cur_sov == 0 and cur_wh == 0:
                    continue

                best_dx, best_dy = lbl.new_dx, lbl.new_dy
                best_score = cur_score
                for rank, (cdx, cdy) in enumerate(value_nudge_candidates(lbl)):
                    sc, lov, sov, wh = label_cost(
                        lbl, cdx, cdy, others, sym_boxes, parsed.wires, rank=rank, anchor=(lbl.dx, lbl.dy)
                    )
                    if sc < best_score - 1e-6:
                        best_score = sc
                        best_dx, best_dy = cdx, cdy
                if best_dx != lbl.new_dx or best_dy != lbl.new_dy:
                    lbl.new_dx, lbl.new_dy = best_dx, best_dy
                    moved = True
            if not moved:
                break

    for lbl in vis_labels:
        wh_repaired = (lbl.orig_w == 0 or lbl.orig_h == 0) and bool(lbl.text)
        if lbl.new_dx != lbl.dx or lbl.new_dy != lbl.dy or wh_repaired:
            changes.append({
                "elem": lbl.elem_name,
                "type": lbl.elem_type,
                "k": lbl.k,
                "text": lbl.text,
                "t0": lbl.t0,
                "old_dxdy": (lbl.dx, lbl.dy),
                "new_dxdy": (lbl.new_dx, lbl.new_dy),
                "old_abs": (lbl.abs_x, lbl.abs_y),
                "new_abs": (lbl.sx + lbl.new_dx, lbl.sy + lbl.new_dy),
                "wh_repaired": wh_repaired,
                "w": lbl.w,
                "h": lbl.h,
            })
    return changes


def create_backup(slg_path: Path, proj_label: str) -> Path:
    root = app_dir() / "backups"
    root.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    safe_proj = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in proj_label) or "slg"
    bak_dir = root / f"before_layout_{safe_proj}_{ts}"
    suffix = 1
    while bak_dir.exists():
        bak_dir = root / f"before_layout_{safe_proj}_{ts}_{suffix}"
        suffix += 1
    bak_dir.mkdir(parents=True)
    bak_file = bak_dir / slg_path.name
    shutil.copy2(slg_path, bak_file)
    return bak_file


def apply_changes(parsed: ParsedSLG, changes: list[dict], proj_label: str) -> Path:
    bak_file = create_backup(parsed.path, proj_label)
    buf = bytearray(parsed.data)
    orig_len = len(buf)

    for ch in changes:
        t0 = ch["t0"]
        ndx, ndy = ch["new_dxdy"]
        nax, nay = ch["new_abs"]
        if ch["wh_repaired"]:
            struct.pack_into("<4H", buf, t0 + 64, ch["w"], ch["h"], ch["w"], ch["h"])
        struct.pack_into("<ii", buf, t0 + 78, ndx, ndy)
        struct.pack_into("<ii", buf, t0 + 113, nax, nay)

    assert len(buf) == orig_len, "内部错误：文件长度发生变化"
    tmp = parsed.path.with_suffix(parsed.path.suffix + ".new")
    try:
        tmp.write_bytes(bytes(buf))
        # 先对临时文件回读校验所有五重不变量及 abs == sym + dxdy，通过后再原子替换
        parse_slg(tmp, verify_abs_sync=True)
        os.replace(tmp, parsed.path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        shutil.copy2(bak_file, parsed.path)
        raise
    return bak_file


def infer_proj_label(slg_path: Path) -> str:
    if slg_path.parent.name.lower() == "slg" and slg_path.parent.parent.name:
        return slg_path.parent.parent.name
    return slg_path.stem


def resolve_target(target_str: str) -> Path:
    p = Path(target_str)
    if p.is_file():
        return p.resolve()
    if p.is_dir():
        cand = p / "slg" / "SLG_1.slg"
        if cand.is_file():
            return cand.resolve()
    install = find_psasp_install_dir()
    if install:
        cand = install / ".program" / target_str / "slg" / "SLG_1.slg"
        if cand.is_file():
            return cand.resolve()
    raise FileNotFoundError(f"找不到目标 SLG 文件或工程名: {target_str}")


def print_summary(parsed: ParsedSLG, before: dict[str, int], after: dict[str, int], changes: list[dict]) -> None:
    print(f"\n文件: {parsed.path} ({len(parsed.data)} 字节)")
    print(
        f"元件: 母线 {parsed.counts[0]} | 发电机 {parsed.counts[1]} | "
        f"负荷 {parsed.counts[2]} | 交流线 {parsed.counts[3]} | "
        f"双绕组变 {parsed.counts[5]} | 导线 {len(parsed.wires)} 条"
    )
    if parsed.partial_parse:
        print("[提示] 检测到保留类型 slots[4]!=0，已安全仅处理母线/发电机/负荷/交流线。")
    print(
        f"碰撞统计（共 {before['total_visible']} 个可见标签）:\n"
        f"  整理前: 压图标={before['symbol_overlap']}, 字叠字={before['label_overlap']}, 压导线={before['wire_cross']}, 总冲突标签={before['any_collision']}\n"
        f"  整理后: 压图标={after['symbol_overlap']}, 字叠字={after['label_overlap']}, 压导线={after['wire_cross']}, 总冲突标签={after['any_collision']}"
    )
    if not changes:
        print("\n没有需要调整的标签。")
        return
    print(f"\n计划调整 {len(changes)} 个标签:")
    for ch in changes:
        tag = f"L[{ch['k']}]"
        extra = " [补齐宽高]" if ch["wh_repaired"] else ""
        print(
            f"  {ch['type']:7s} {ch['elem']:8s} {tag} {ch['text']!r:14s}: "
            f"dxdy {ch['old_dxdy']} -> {ch['new_dxdy']}  "
            f"abs {ch['old_abs']} -> {ch['new_abs']}{extra}"
        )


def list_backups() -> list[Path]:
    root = app_dir() / "backups"
    if not root.is_dir():
        return []
    items = []
    for d in sorted(root.iterdir(), key=lambda p: p.name, reverse=True):
        if d.is_dir() and d.name.startswith("before_layout_"):
            for f in d.glob("*.slg"):
                items.append(f)
    return items


def restore_backup(bak_path: str | Path, target_slg: Path | None = None) -> Path:
    bak = Path(bak_path).resolve()
    if not bak.is_file():
        raise FileNotFoundError(f"找不到备份文件: {bak}")
    if target_slg is None:
        # 尝试从 before_layout_<proj>_<ts> 推导工程路径
        parent_name = bak.parent.name
        if parent_name.startswith("before_layout_"):
            body = parent_name[len("before_layout_"):]
            parts = body.rsplit("_", 2)
            proj = parts[0] if len(parts) == 3 else body
            install = find_psasp_install_dir()
            if install:
                cand = install / ".program" / proj / "slg" / bak.name
                if cand.is_file():
                    target_slg = cand
    if target_slg is None:
        raise ValueError("无法自动推断恢复目标，请通过 --target 或交互菜单指定目标 SLG 路径")
    shutil.copy2(bak, target_slg)
    parse_slg(target_slg, verify_abs_sync=True)
    return target_slg


def run_on_slg(slg_path: Path, relayout_all: bool, names_only: bool, dry_run: bool, auto_yes: bool) -> int:
    parsed = parse_slg(slg_path)
    before = count_collisions(parsed)
    changes = optimize_layout(parsed, relayout_all=relayout_all, names_only=names_only)
    after = count_collisions(parsed)
    print_summary(parsed, before, after, changes)

    if dry_run or not changes:
        if dry_run:
            print("\n[--dry-run 预览模式] 未写入任何文件。")
        return 0

    if psasp_running():
        print("\n[注意] 检测到 PSASP.exe 正在运行：请确认已在软件内点击【关闭当前工程】（无需退出软件和停 MySQL），否则 PSASP 保存时会覆写冲掉本次修改！")

    if not auto_yes:
        ans = input("\n确认写入以上修改（会自动备份原文件）？[y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("已取消写入。")
            return 0

    if not dir_writable(slg_path.parent):
        if not is_admin() and relaunch_as_admin():
            return 0
        raise PermissionError(f"对 {slg_path.parent} 没有写权限，请以管理员身份运行。")

    bak = apply_changes(parsed, changes, infer_proj_label(slg_path))
    print(f"\n[完成] 已写入并校验通过！原文件已备份至:\n  {bak}")
    print("请在 PSASP 中重新打开工程查看单线图效果。")
    return 0


def interactive_menu() -> int:
    print("=" * 64)
    print("  PSASP7 单线图（SLG）图元标签智能整理工具 [测试版]")
    print("=" * 64)
    print("提示：无需关闭 PSASP7 软件和 MySQL 服务！")
    print("      只需先在 PSASP7 中点击【关闭当前工程】，改完再重新打开即可。\n")
    if psasp_running():
        print("[注意] 检测到 PSASP.exe 正在运行：请确认已在软件内点击【关闭当前工程】（无需退出软件和停 MySQL），否则 PSASP 保存时会覆写冲掉本次修改！\n")

    projects = discover_projects()
    target_slg: Path | None = None
    if projects:
        print("已发现以下 PSASP7 工程：")
        for idx, (name, slg) in enumerate(projects, 1):
            try:
                p = parse_slg(slg)
                st = count_collisions(p)
                z_cnt = sum(1 for e in p.elements if e.type_id != 1 and e.labels[0].dx == 0 and e.labels[0].dy == 0)
                info = f"元件={len(p.elements):2d}, (0,0)压图={z_cnt:2d}, 冲突标签={st['any_collision']:2d}"
            except Exception as ex:
                info = f"解析失败: {ex}"
            print(f"  [{idx}] {name:<14s} ({info})")
        print("  [0] 手动输入 SLG 文件路径")
        sel = input("\n请选择工程编号: ").strip()
        if sel.isdigit() and 1 <= int(sel) <= len(projects):
            target_slg = projects[int(sel) - 1][1]
        elif sel == "0":
            raw = input("请输入 SLG 文件路径: ").strip().strip('"')
            target_slg = resolve_target(raw)
        else:
            print("无效选择，已退出。")
            return 1
    else:
        raw = input("未自动检测到 PSASP7 .program 目录，请拖入或输入 SLG 文件路径: ").strip().strip('"')
        if not raw:
            return 1
        target_slg = resolve_target(raw)

    print(f"\n当前目标: {target_slg}")
    print("请选择操作模式：")
    print("  [1] 安全整理（推荐：修复压图标/清零标签 + 推开碰撞，保留已手动拖好的干净位置）")
    print("  [2] 全图统一重排（全部元件名称按最优位置重排 + 数值防重叠）")
    print("  [3] 仅预览效果（不修改文件）")
    print("  [4] 从历史备份恢复")
    print("  [0] 退出")
    mode = input("\n请输入选项 [1]: ").strip() or "1"

    if mode == "0":
        return 0
    if mode == "4":
        baks = list_backups()
        if not baks:
            print("未找到任何 before_layout_* 备份。")
            return 0
        print("\n可用备份（按时间倒序）：")
        for i, b in enumerate(baks[:15], 1):
            print(f"  [{i}] {b.parent.name}/{b.name}")
        bsel = input("\n请选择要恢复的备份编号: ").strip()
        if not (bsel.isdigit() and 1 <= int(bsel) <= min(len(baks), 15)):
            print("已取消。")
            return 0
        restored = restore_backup(baks[int(bsel) - 1], target_slg)
        print(f"[完成] 已从备份恢复: {restored}")
        return 0

    relayout_all = (mode == "2")
    dry_run = (mode == "3")
    return run_on_slg(target_slg, relayout_all=relayout_all, names_only=False, dry_run=dry_run, auto_yes=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="PSASP7 SLG 图元标签智能整理工具")
    parser.add_argument("target", nargs="?", help="SLG 文件路径或 PSASP 工程名（如 B1_2）")
    parser.add_argument("--all", action="store_true", help="全图统一重排全部 L[0] 名称标签")
    parser.add_argument("--names-only", action="store_true", help="仅调整元件名称标签 L[0]，不动数值/潮流标注")
    parser.add_argument("--dry-run", action="store_true", help="仅预览计算结果，不写入磁盘")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过交互确认直接写入")
    parser.add_argument("--restore", metavar="BAK_FILE", help="从指定备份文件恢复")
    args = parser.parse_args()

    try:
        if args.restore:
            t_slg = resolve_target(args.target) if args.target else None
            if t_slg is not None and not dir_writable(t_slg.parent) and not is_admin():
                if relaunch_as_admin():
                    return 0
                raise PermissionError(f"对 {t_slg.parent} 没有写权限，请以管理员身份运行。")
            restored = restore_backup(args.restore, t_slg)
            print(f"[完成] 已从备份恢复: {restored}")
            return 0

        if not args.target:
            if not is_admin():
                if relaunch_as_admin():
                    return 0
                print("[提示] 未获取管理员权限，Program Files (x86) 下的工程仅可预览，无法直接写入。\n")
            rc = interactive_menu()
            if not args.yes:
                input("\n按回车键退出...")
            return rc

        target_slg = resolve_target(args.target)
        if not args.dry_run and not dir_writable(target_slg.parent) and not is_admin():
            if relaunch_as_admin():
                return 0
            raise PermissionError(f"对 {target_slg.parent} 没有写权限，请以管理员身份运行。")
        rc = run_on_slg(
            target_slg,
            relayout_all=args.all,
            names_only=args.names_only,
            dry_run=args.dry_run,
            auto_yes=args.yes,
        )
        # 若通过拖拽文件到 exe 启动（无 --yes 且无 --dry-run），停留以便查看输出
        if getattr(sys, "frozen", False) and not args.yes and not args.dry_run:
            input("\n按回车键退出...")
        return rc
    except Exception as exc:
        print(f"\n[错误] {exc}", file=sys.stderr)
        if getattr(sys, "frozen", False) and not args.yes:
            input("\n按回车键退出...")
        return 1


if __name__ == "__main__":
    sys.exit(main())
