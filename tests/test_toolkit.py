#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
psasp-course-toolkit 离线回归测试套件（不依赖真实 PSASP 环境）
运行方式: python -m unittest discover -s tests -v
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import docx_to_json
import psasp_calc
import psasp_data
import psasp_jobs
import psasp_lf_jobs
import slg_layout


class TestPsaspCalc(unittest.TestCase):
    def test_demo_compute_and_bat_exe_runner(self):
        cfg = json.loads((ROOT / "cases" / "case_DEMO.json").read_text(encoding="utf-8-sig"))
        res = psasp_calc.compute_all(cfg)
        self.assertAlmostEqual(res["ZB"], 529.0, places=4)
        self.assertEqual(len(res["lines"]), 12)
        self.assertEqual(len(res["t2w"]), 3)
        self.assertEqual(len(res["gens_big"]), 4)
        self.assertEqual(len(res["loads_big"]), 4)

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td)
            psasp_calc.write_batch_scripts(out_dir, "psasp-data.exe")
            big_txt = (out_dir / "apply_big_mode.bat").read_bytes().decode("gbk")
            self.assertNotIn('python "%TOOL%"', big_txt)
            self.assertIn('"%TOOL%" bus apply', big_txt)

            psasp_calc.write_batch_scripts(out_dir, r"%~dp0..\..\psasp_data.py")
            big_py = (out_dir / "apply_big_mode.bat").read_bytes().decode("gbk")
            self.assertIn('python "%TOOL%" bus apply', big_py)

    def test_markdown_has_engineering_notes_and_decimal_aux(self):
        cfg = json.loads((ROOT / "cases" / "case_DEMO.json").read_text(encoding="utf-8-sig"))
        res = psasp_calc.compute_all(cfg)
        with tempfile.TemporaryDirectory() as td:
            md = psasp_calc.write_markdown_report(cfg, res, Path(td))
            txt = md.read_text(encoding="utf-8")
            self.assertIn("7.5%", txt)
            self.assertIn("X0 = X1", txt)


class TestPsaspJobs(unittest.TestCase):
    def test_infer_faults_demo_4_points(self):
        cfg = json.loads((ROOT / "cases" / "case_DEMO.json").read_text(encoding="utf-8-sig"))
        dur, fline, fpct, segs = psasp_jobs.infer_faults_from_case(cfg)
        self.assertEqual(dur, 10.0)
        self.assertEqual(fline, "L36_1")
        self.assertEqual(fpct, 50)
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[0], (2.0, 2.2, "ABG"))
        self.assertEqual(segs[1], (2.5, 2.8, "ABG"))
        self.assertEqual(segs[2], (2.8, 10.0, "OPEN"))

    def test_infer_faults_3_items_no_index_error(self):
        cfg = {
            "transient_fault": {
                "duration_s": 10.0,
                "line": "L36_1",
                "location_pct": 40,
                "sequence": [
                    {"t_s": 1.0, "event": "ABG"},
                    {"t_s": 1.2, "event": "clear"},
                    {"t_s": 2.0, "event": "ABG"},
                ],
            }
        }
        _, _, _, segs = psasp_jobs.infer_faults_from_case(cfg)
        self.assertEqual(segs, [])


class TestDocxToJson(unittest.TestCase):
    def test_safe_import_without_python_docx(self):
        with mock.patch.dict(sys.modules, {"docx": None}):
            sys.modules.pop("docx_to_json", None)
            import docx_to_json as reloaded
            self.assertIsNone(reloaded.docx)
            with self.assertRaises(ImportError):
                reloaded.parse_docx("nonexistent.docx")

    def test_duration_regex_matches_both_wordings(self):
        defaults = []
        v1 = docx_to_json._float_match(
            r"仿真(?:时长|时间)[^\d\n]{0,6}([\d.]+)\s*s", "仿真时长10s", 10.0,
            defaults_log=defaults, field_label="dur"
        )
        v2 = docx_to_json._float_match(
            r"仿真(?:时长|时间)[^\d\n]{0,6}([\d.]+)\s*s", "仿真时间取 15s", 10.0,
            defaults_log=defaults, field_label="dur"
        )
        v3 = docx_to_json._float_match(
            r"仿真(?:时长|时间)[^\d\n]{0,6}([\d.]+)\s*s", "无匹配文本", 10.0,
            defaults_log=defaults, field_label="dur"
        )
        self.assertEqual(v1, 10.0)
        self.assertEqual(v2, 15.0)
        self.assertEqual(v3, 10.0)
        self.assertEqual(defaults, ["dur=10.0"])

    def test_tap_pct_main_tap_and_percentage(self):
        cases = [
            ("变比10.5kV/242kV±2×2.5%，抽头运行在主抽头。", 0.0, False),
            ("变比13.8kV/242kV±2×2.5%，抽头运行在＋5%抽头。", 5.0, False),
            ("抽头运行在-5%抽头", -5.0, False),
            ("抽头位于 2.5% 位置", 2.5, False),
            ("本题没写抽头相关描述", 0.0, True),
        ]
        for text, want, unknown in cases:
            val, unk = docx_to_json.parse_tap_pct(text)
            self.assertAlmostEqual(val, want, places=6, msg=text)
            self.assertEqual(unk, unknown, text)

    def test_ask_tap_pct_prompts_only_when_unknown(self):
        cfg = {"_tap_unknown": True,
               "transformers": [{"tap_pct": 0.0}, {"tap_pct": 0.0}]}
        with mock.patch("builtins.input", return_value="5"):
            docx_to_json.ask_tap_pct(cfg)
        self.assertEqual([t["tap_pct"] for t in cfg["transformers"]], [5.0, 5.0])
        self.assertNotIn("_tap_unknown", cfg)

        cfg2 = {"_tap_unknown": True, "transformers": [{"tap_pct": 0.0}]}
        with mock.patch("builtins.input", return_value=""):
            docx_to_json.ask_tap_pct(cfg2)
        self.assertEqual(cfg2["transformers"][0]["tap_pct"], 0.0)

        known = {"transformers": [{"tap_pct": 5.0}]}
        with mock.patch("builtins.input", side_effect=AssertionError("不该提问")):
            self.assertIsNone(docx_to_json.ask_tap_pct(known))

    def test_fault_desc_supports_any_two_buses(self):
        cases = [
            ("（1）1s时，在节点1和节点3的线路50%处发生两相接地故障，1.3s时故障切除",
             ("Bus1", "Bus3"), 50.0),
            ("在#2与#5的线路30%处发生短路", ("Bus2", "Bus5"), 30.0),
            ("（1）2s时，在节点3和发电厂G的线路40%处发生两相接地故障", ("Bus3", "Bus6"), 40.0),
            ("在节点5和G的线路70%处发生单相接地故障", ("Bus5", "Bus6"), 70.0),
            ("本题没有暂态故障描述", None, None),
        ]
        for text, pair, pct in cases:
            got_pair, got_pct = docx_to_json.parse_fault_desc(text)
            self.assertEqual(got_pair, pair, text)
            if pct is None:
                self.assertIsNone(got_pct)
            else:
                self.assertAlmostEqual(got_pct, pct, places=6)

    def test_corridor_fault_mark_for_non_g_pair(self):
        c = docx_to_json.make_corridor(3, 1, 20, ("Bus1", "Bus3"), 50.0)
        self.assertEqual(c["prefix"], "L13")
        self.assertEqual(c["i_bus"], "Bus1")
        self.assertEqual(c["fault_mark"], "50% 故障点")
        other = docx_to_json.make_corridor(2, 4, 10, ("Bus1", "Bus3"), 50.0)
        self.assertNotIn("fault_mark", other)
        no_fault = docx_to_json.make_corridor(1, 3, 20, None, None)
        self.assertNotIn("fault_mark", no_fault)

    def test_png_flatten_white_pure_python(self):
        import struct
        import zlib

        def chunk(tag, data):
            return (struct.pack(">I", len(data)) + tag + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

        # 2x2 RGBA：全透明 / 半透明红 / 不透明黑 / 全透明
        rows = [
            bytes([0, 0, 0, 0, 255, 0, 0, 128]),
            bytes([0, 0, 0, 255, 255, 255, 255, 0]),
        ]
        raw = b"".join(b"\x00" + r for r in rows)
        src_png = (b"\x89PNG\r\n\x1a\n"
                   + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
                   + chunk(b"IDAT", zlib.compress(raw))
                   + chunk(b"IEND", b""))

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.png"
            dst = Path(td) / "out.png"
            src.write_bytes(src_png)
            self.assertTrue(docx_to_json._png_flatten_white(src, dst))

            blob = dst.read_bytes()
            pos, idat, ihdr = 8, b"", None
            while pos < len(blob):
                size = struct.unpack(">I", blob[pos:pos + 4])[0]
                tag = blob[pos + 4:pos + 8]
                body = blob[pos + 8:pos + 8 + size]
                if tag == b"IHDR":
                    ihdr = struct.unpack(">IIBBBBB", body)
                elif tag == b"IDAT":
                    idat += body
                pos += 12 + size
            width, height, depth, ctype = ihdr[0], ihdr[1], ihdr[2], ihdr[3]
            self.assertEqual((width, height, depth, ctype), (2, 2, 8, 2))  # RGB 无 alpha
            data = zlib.decompress(idat)
            stride = width * 3

            def px(x, y):
                base = y * (stride + 1) + 1 + x * 3
                return tuple(data[base:base + 3])

            self.assertEqual(px(0, 0), (255, 255, 255))     # 透明 -> 白
            self.assertEqual(px(1, 0), (255, 127, 127))     # 半透明红压白
            self.assertEqual(px(0, 1), (0, 0, 0))           # 不透明黑保留
            self.assertEqual(px(1, 1), (255, 255, 255))


class TestLfJobs(unittest.TestCase):
    def test_signature_defaults(self):
        import inspect
        sig = inspect.signature(psasp_lf_jobs.run_lf_jobs)
        for k in ("db", "big_json", "small_json", "big_name", "small_name",
                  "scheme_name", "write", "force", "myisamchk_exe", "port", "backup_root"):
            self.assertIn(k, sig.parameters)
        self.assertEqual(sig.parameters["big_name"].default, "作业_1")
        self.assertEqual(sig.parameters["small_name"].default, "作业_2")
        self.assertFalse(sig.parameters["write"].default)

    def test_missing_tables_returns_2(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(psasp_lf_jobs.run_lf_jobs(Path(td), write=False), 2)


class TestAclineNormalize(unittest.TestCase):
    @staticmethod
    def _rec(name, i, j, idno, rid=None):
        return {"ID_Name": name, "I_Name": i, "J_Name": j, "ID_No": idno,
                "ID": rid if rid is not None else abs(hash(name)) % 10000}

    def test_bus_num_strict_rejects_copies(self):
        self.assertEqual(psasp_data._bus_num_strict("Bus12"), 12)
        self.assertIsNone(psasp_data._bus_num_strict("Bus1*1"))
        self.assertIsNone(psasp_data._bus_num_strict("母线3"))

    def test_plan_normalize_sorts_by_number_not_string(self):
        # 字符串序 Bus10 < Bus2，按母线号则 10 > 2，必须判为反向
        recs = [self._rec("AC_9", "Bus10", "Bus2", 0),
                self._rec("AC_8", "Bus2", "Bus10", 1)]
        plan, _ = psasp_data.plan_acline_names(recs, normalize=True)
        self.assertEqual([p["new"] for p in plan], ["L210_1", "L210_2"])
        self.assertEqual([p["new_idno"] for p in plan], [0, 1])
        self.assertEqual([p["rev"] for p in plan], [True, False])

    def test_plan_normalize_keeps_idno_order_and_fixes_collision(self):
        # 同通道两回都是 ID_No=0：按名字排序后编 0/1
        recs = [self._rec("AC_20", "Bus5", "Bus4", 0),
                self._rec("AC_19", "Bus4", "Bus5", 0)]
        plan, _ = psasp_data.plan_acline_names(recs, normalize=True)
        self.assertEqual([p["new"] for p in plan], ["L45_1", "L45_2"])
        self.assertEqual([p["new_idno"] for p in plan], [0, 1])
        self.assertEqual([p["rev"] for p in plan], [False, True])


class TestCallSignatures(unittest.TestCase):
    """静态检查：本工程内函数调用不能缺少必填位置参数（曾出现 ask_num 少传 example）。"""

    FILES = ("psasp_menu.py", "psasp_data.py", "psasp_jobs.py", "psasp_lf_jobs.py")

    def test_local_calls_supply_required_args(self):
        import ast
        problems = []
        for fname in self.FILES:
            tree = ast.parse((ROOT / fname).read_text(encoding="utf-8"))
            sigs = {}
            for node in tree.body:
                if isinstance(node, ast.FunctionDef):
                    pos = node.args.posonlyargs + node.args.args
                    req = len(pos) - len(node.args.defaults)
                    sigs[node.name] = ([a.arg for a in pos], req,
                                       bool(node.args.vararg), bool(node.args.kwarg))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                name = node.func.id
                if name not in sigs:
                    continue
                params, req, vararg, kwarg = sigs[name]
                if vararg or kwarg:
                    continue
                supplied = set(params[:len(node.args)])
                if any(kw.arg is None for kw in node.keywords):
                    continue
                supplied |= {kw.arg for kw in node.keywords if kw.arg}
                missing = [n for n in params[:req] if n not in supplied]
                if missing:
                    problems.append("%s:%d %s() 缺少 %s"
                                    % (fname, node.lineno, name, ", ".join(missing)))
        self.assertEqual(problems, [], "\n".join(problems))


class TestStVarInf(unittest.TestCase):
    """暂稳「发电机功角」输出变量：结构样本取自 A1_Grid（PSASP 7.4 自己写出的格式）。"""

    FRM = ROOT / "tests" / "fixtures" / "st_var_inf.frm"

    @staticmethod
    def _decode(row, cols, name):
        import struct
        typ, flen, off = cols[name]
        if typ == "INT":
            return struct.unpack_from("<i", row, off)[0]
        if typ == "SHORT":
            return struct.unpack_from("<h", row, off)[0]
        if typ == "TINY":
            return struct.unpack_from("<b", row, off)[0]
        if typ == "DOUBLE":
            return struct.unpack_from("<d", row, off)[0]
        return row[off:off + flen].rstrip(b"\x00 ").decode("gbk", "replace")

    def test_rows_match_psasp_layout(self):
        rl, cols = psasp_jobs.parse_frm(self.FRM)
        self.assertEqual(rl, 549)
        rows = psasp_jobs.build_st_var_rows(cols, rl, 1, ["G0", "G1", "G2", "G3"], "G0")
        self.assertEqual(len(rows), 4)
        for i, row in enumerate(rows, start=1):
            self.assertEqual(len(row), rl)
            self.assertEqual(row[0], 0xFD)          # PSASP 写出来就是 0xFD
            self.assertEqual(self._decode(row, cols, "ID"), i)
            self.assertEqual(self._decode(row, cols, "Case_No"), 1)
            self.assertEqual(self._decode(row, cols, "Coord_Name"), "发电机功角")
            self.assertEqual(self._decode(row, cols, "ID_Name2"), "G0")
            self.assertEqual(self._decode(row, cols, "Var_Name"),
                             "G%d_G0(deg.)" % (i - 1))

    def test_discover_generators_sorted_and_keeps_offline(self):
        fake = [
            {"ID_Name": "G1", "Valid": 1, "Mode_Ctrl": -1, "Tj": 5.0},
            {"ID_Name": "G0", "Valid": 1, "Mode_Ctrl": 0, "Tj": 50.0},
            {"ID_Name": "G2", "Valid": 0, "Mode_Ctrl": -1, "Tj": 5.0},
        ]
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)
            (db / "ls5_1.frm").write_bytes(b"")
            (db / "ls5_1.MYD").write_bytes(b"")
            with mock.patch.object(psasp_jobs, "read_table", return_value=(0, {}, fake)):
                names, ref = psasp_jobs.discover_generators(db, 1)
        self.assertEqual(names, ["G0", "G1", "G2"])   # 参考机在前；停机的 G2 也保留
        self.assertEqual(ref, "G0")


class TestPsaspDataSafety(unittest.TestCase):
    def test_all_5_tables_rec_len(self):
        expected = {"acline": 1285, "load": 757, "generat": 821, "t2w": 1067, "bus": 445}
        for name, exp in expected.items():
            t = psasp_data.Table(name)
            self.assertEqual(t.rec_len, exp)
            self.assertEqual(psasp_data.TABLES[name]["rec_len"], exp)

    def test_round_half_up(self):
        self.assertEqual(psasp_data.round_half_up(2.5, 0), 3.0)
        self.assertEqual(psasp_data.round_half_up(0.005, 2), 0.01)

    def test_flip_t2w_involution_and_zero_tk(self):
        rec = {
            "I_Name": "Bus7", "J_Name": "Bus6",
            "I_Conn": "D", "J_Conn": "YG", "Zero_Conn": "JG",
            "Tk": 1.25,
            "Rz0I": 0.1, "Xz0I": 0.2, "Rz0J": 0.3, "Xz0J": 0.4,
            "Rz0Iohm": 1.0, "Xz0Iohm": 2.0, "Rz0Johm": 3.0, "Xz0Johm": 4.0,
            "TapMax1": 5, "TapMax2": 9, "TapMin1": -5, "TapMin2": -9,
            "P0_Tap1": 1, "P0_Tap2": 2, "Vstep_Tap1": 2.5, "Vstep_Tap2": 1.25,
            "V0_Tap1": 13.8, "V0_Tap2": 242.0, "Vpos_Tap1": 0, "Vpos_Tap2": 2,
        }
        flipped = psasp_data._flip_t2w(rec)
        self.assertAlmostEqual(flipped["Tk"], 0.8, places=6)
        self.assertEqual(flipped["Zero_Conn"], "IG")
        self.assertEqual(flipped["V0_Tap1"], 242.0)
        self.assertEqual(flipped["V0_Tap2"], 13.8)
        restored = psasp_data._flip_t2w(flipped)
        for k, v in rec.items():
            if isinstance(v, float):
                self.assertAlmostEqual(restored[k], v, places=6)
            else:
                self.assertEqual(restored[k], v)

        rec_zero = dict(rec, Tk=0.0)
        self.assertEqual(psasp_data._flip_t2w(rec_zero)["Tk"], 0.0)

    def test_psasp_running_fail_closed_on_timeout(self):
        err = subprocess.TimeoutExpired("tasklist", 10)
        with mock.patch("subprocess.run", side_effect=err):
            self.assertIsNone(psasp_data.psasp_running())
            self.assertIsNone(psasp_jobs.psasp_running())
            self.assertIsNone(slg_layout.psasp_running())

    def test_find_service_none_returns_none(self):
        self.assertIsNone(psasp_data.find_service(None))

    def test_read_nodes_rejects_misaligned_file(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)
            (db / "cdb_node.MYD").write_bytes(b"\xff" * 100)
            with self.assertRaises(SystemExit):
                psasp_data.read_nodes(db)

    def test_discover_reads_config_port_and_service(self):
        fake_cfg = {"port": 3309, "service": "custom_psasp_mysql"}
        orig_port, orig_svc = psasp_data.CFG["port"], psasp_data.CFG["service"]
        try:
            with mock.patch.object(psasp_data, "load_config", return_value=fake_cfg), \
                 mock.patch.object(psasp_data, "find_install_dir", return_value=None), \
                 mock.patch.dict("os.environ", {}, clear=False):
                psasp_data.discover(verbose=False)
                self.assertEqual(psasp_data.CFG["port"], 3309)
                self.assertEqual(psasp_data.CFG["service"], "custom_psasp_mysql")
        finally:
            psasp_data.CFG["port"], psasp_data.CFG["service"] = orig_port, orig_svc


if __name__ == "__main__":
    unittest.main()
