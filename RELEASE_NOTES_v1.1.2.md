# v1.1.2（2026-12-01）— 四方代码审计安全与稳定性加固版

本次版本不堆砌新功能，专注于根据四轮独立代码审计结果全面修复**数据写入安全、异常回滚、Word 解析精度与跨机兼容性**，并首次引入离线自动化回归测试套件与一键构建脚本。

## 本次提供

| 文件 | 说明 |
|---|---|
| `psasp-menu.exe` | 交互式菜单版（14.89 MB，内嵌 UAC 清单、零 Python 依赖，内置 Word 解析 + 标幺算参 + 5 表灌数 + 作业写入 + 标签整理） |
| `psasp-data.exe` | 纯命令行版（8.29 MB，供脚本与 AI Agent 自动化调用） |
| `USAGE.md` | 5 步极简速通操作手册 |
| `SHA256SUMS.txt` | 可执行文件 SHA-256 校验值 |

## 核心修复一览

### 1. 数据安全与回滚加固
- **菜单「一键写入计算作业」真正停服与基准潮流选择**：`jobs_flow` 统一复用 `guard_write(..., stop_service=True)` 并在 `finally` 中自动重启服务；不再写死 `作业_1`，自动识别工程内唯一潮流作业或弹窗选择（兼容 `大方式` 等自定义名称）。
- **防误停无关 MySQL 服务**：`find_service()` 改为完整 `mysql_dir` 路径精确匹配，彻底避免误停用户本机的 `MySQL80` 等无关服务。
- **安全闸门 fail-closed**：`psasp_running()` 统一为三态（`True / False / None`），`tasklist` 超时或异常时默认拒绝写入。
- **索引重建失败全量自动回滚**：`cmd_rename` / `cmd_autoname` / `cmd_direction` / `cmd_sync_node` 全部纳入 `cdb_node` 备份与 `BaseException` 自动回滚；`psasp_jobs.py` 索引失败自动恢复原表并清理新建空表；`slg_layout.py` 改为写 `.slg.new` → 回读校验 → `os.replace()` 原子替换。
- **跨表导入全表闸门**：`write_multi()` 写入前校验全部参与表的结构长度，不再只检查第一张表。
- **去硬编码与 N-2 健壮性**：`psasp_jobs.py` 改由 `MYSQL_INSTALL_DIR.TXT` 探测 `myisamchk.exe` 与端口并提前至预演阶段检查；N-2 配对遇三回及以上并联线改按两两组合生成。

### 2. Word 解析、兼容性与工程规范
- **仿真时长正则与默认值提醒**：`docx_to_json.py` 同时兼容「仿真时长」与「仿真时间」（实测 A1 `15s` 与 B1 `10s` 均 0 误差提取）；任何走默认值的字段自动醒目列出 `[!]`；无 `python-docx` 时不再导致源码版菜单启动即退。
- **批处理与 BOM 兼容**：`apply_*.bat` 对 `.exe` 直接调用（不再拼 `python psasp-data.exe`）；菜单读取 JSON 统一改 `utf-8-sig` 兼容记事本 UTF-8 BOM；明确拒收旧版 `.doc` 并提示另存为 `.docx`。
- **表结构与配置修复**：补齐 `acline(1285)` / `load(757)` / `cdb_node(537)` 记录长度硬校验；`_flip_t2w` 补换 6 对分接头字段且 `Tk=0` 保持 0；`discover()` 正确读取 `psasp_config.json` 的 `port/service`；`net stop/start` 移除 `shell=True`。
- **测试与构建**：新增 `tests/test_toolkit.py`（现 18 项离线回归测试全绿）与 `build.ps1`（PowerShell 5.1 兼容一键打包脚本）；`cases/case_DEMO.json` 补齐 4 时间点暂态故障序列。

### 3. Word 一键算参体验
- **拓扑图透明底铺白**：Word 里的拓扑图多为“透明底 + 黑字”，在 Win11 深色照片查看器里糊成一团。`extract_first_image()` 现在检测 RGBA/LA/P 透明通道并合成到纯白 `#FFFFFF`；文件名改为 `psasp_topo_<题号>.png`，多套题不再互相覆盖；目标文件被看图器占用时自动退到 `_2/_3` 而不是写失败。Pillow 可用时走 Pillow，exe 内（已排除 PIL）走内置 PNG 解码器，两条路径输出逐像素一致。
- **主变抽头识别**：`抽头运行在主抽头 / 额定抽头 / 中间抽头` 直接判为 0.0%，不再进“未匹配默认值”告警；只有既没有百分比、也没有上述字样时，才在交互阶段提问（回车 = 0.0%，可输 `+5 / -2.5`）。`--lines` 非交互模式按 0.0% 处理并明确提示。
- **暂态故障支持任意两站**：`在节点1和节点3的线路50%处`、`#1与#2`、`节点3和发电厂G` 三种写法都能识别，并把故障点标到对应通道（A2 → `L13_1 (Bus1 -> Bus3)` 50%，B1 → `L36_1 (Bus3 -> Bus6)` 40%）。
- **线路输入提示澄清**：明确“每条双回通道只输一次，程序自动生成 `_1/_2`”；0 条时可直接输入 `q` 放弃，不再和“直接回车结束”自相矛盾。
- **回归测试**：13 → 18 项（新增抽头解析、故障两站解析、非 G 通道 `fault_mark`、纯 Python PNG 白底合成，A2/B1/A1 三份题目 `--lines` 实测通过）。

### 4. 交流线统一方向 + 规范回路号
- 交流线智能重命名新增 `[Y/n]` 询问（**默认 y**）：改名 `L<小><大>_1/_2` 的同时，
  交换反向线的 `I_Name`/`J_Name` 与 `I_Break`/`J_Break`，并按 `_1=0 / _2=1` 规范 `ID_No`。
- 必要性：唯一索引是 `(I_Name, J_Name, ID_No)`。同通道两条反向线（如 AC_19/AC_20，ID_No 都是 0）
  只换方向不重编号，`myisamchk` 会直接 `Duplicate key` 中止；规范后 `-c` 校验通过。
- **前提**：母线名已统一为 `Bus1..BusN`。检测到 `Bus1*1` 这类带 `*` 的名字直接拒绝并提示先做母线重命名，不猜编号。
- 排序按母线**编号**（Bus2 < Bus10，不受字符串序影响）；组内保留现有 `ID_No` 顺序，`_1` 不会与 `_2` 对调。
- 命令行等价写法：`psasp-data.exe acline autoname --normalize-direction [--yes]`。
- 实测：A2 副本（母线改为 Bus1..Bus9 后）6 条线 → `L12_1/2`、`L24_1/2`、`L45_1/2`，
  5 条翻转、1 条重编号，唯一键无重复，索引重建 + `-c` 通过；重复执行幂等。

## SHA-256 校验值

```text
3a3830365d93bffacc8ec17784883153c29d35d286f6f4ace6521df03651d4b2  psasp-menu.exe
9d648a26d493df73b149dbf2f2c08617463bd887dcf6ac326fd8ed029f6e9e8c  psasp-data.exe
```
