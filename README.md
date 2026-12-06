# PSASP 7.4 电力系统课程设计自动化工具包 (psasp-course-toolkit)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-green.svg)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)](#)

> 当前版本 **v1.2.2**（2026-12-06）：主流程 1→5 一键通关；菜单 4 写暂稳作业时自动勾选全网「发电机功角」输出变量（算完直接出曲线），同步保留 `myisamchk -r` 全量索引重建。

专为电气工程专业 **PSASP 7.4 电力系统运行方式分析课程设计** 打造的一站式效率工具：
**Word 题目半自动提取 → 全网标幺值自动计算 → 一键生成建模蓝图与 CSV/JSON → 智能重命名与直写 PSASP 数据库**。

> **适用题型说明**：适用于典型的 **220 kV / 110 kV 电力系统运行方式分析与计算** 课程设计（含大/小方式潮流、全网 N-1 / 同塔双回 N-2、国标 GB/T 15544 三相短路及暂态稳定故障序列仿真）。
> 仓库提供了一份完全虚构脱敏的示例任务书 **[`cases/示例题目_DEMO.docx`](cases/示例题目_DEMO.docx)**（不含任何真实学校或考题信息），可直接拖进 `psasp-menu.exe` 体验全流程，或对照判断您的任务书是否适用。

告别在 PSASP 弹窗里手工敲 180+ 个参数、反复排查零序/变比/抄数错误的痛苦，**熟练 30 分钟、新手 45~60 分钟**零差错完成大/小方式潮流、N-1/N-2、三相短路与暂态稳定全套仿真！

---

## 核心特性

1. **Word 题目半自动解析（`docx_to_json.py`）**：
   - 自动读取 `.docx` 任务书中的负荷表、发电机参数表、线路正/零序单位参数、主变参数、裕度/厂用电率、平衡机参数与暂态故障描述（覆盖 90% 参数）；
   - 自动弹出 Word 里的拓扑图，终端一行输入 6 条双回线路长度（如 `1 2 20，1 3 20，...`），30 秒生成结构化 JSON。
2. **全网标幺值自动计算与导出（`psasp_calc.py`）**：
   - 自动归算 220kV 线路正/零序及 $\pi$ 型半电纳 $B/2^*$、双绕组主变阻抗与非标准变比 $T_k^*$、同步机 Model 0 参数（归算至 $S_B=100\text{ MVA}$）、大/小方式负荷与净出力；
   - 一键输出：参数计算总表（Markdown）、高清空骨架建模参考图（PNG）、5 张表 CSV、跨表改值 JSON 及一键批处理脚本。
3. **PSASP 7.4 数据库直读直写引擎（`psasp_data.py` & `psasp_menu.py`）**：
   - 支持 **母线 `bus`、交流线 `acline`、双绕组变压器 `t2w`、发电机 `generat`、负荷 `load`** 全部 5 张 MyISAM 定长表；
   - 内置 **智能重命名（`autoname`）** 与 **变压器方向检测翻转（`--fix-direction`）**，搭空骨架时连线路和主变的名字都不用手改；
   - 三重安全闸门：**进程/端口检测 → 写前自动备份 → 原子替换 + 回读校验**，支持一条命令 `restore` 回滚。
4. **题目 Word 一键算参（菜单 1，内置 `docx_to_json.py` + `psasp_calc.py`）**：
   - 给题目 `.docx` 四种方式：`Ctrl+V` 粘贴 / 输入 `v` 读剪贴板 / 直接回车自动扫描（工程目录·桌面·下载·文档）/ 把 Word 拖到 `psasp-menu.exe` 图标上（管理员窗口收不到拖放，这是 Windows 的 UIPI 限制）；
   - 自动提取 90% 参数 → 弹出拓扑图 → 手补 6 条双回线长；
   - 直接生成 `cases/case_<题号>.json`、`output/<题号>/` 下的参数总表、7 份 CSV、大/小方式改值 JSON；
   - **不依赖系统 Python**，也不需要 matplotlib（缺了只跳过建模参考图）。

5. **大/小方式潮流作业一键生成（`psasp_lf_jobs.py`，菜单 3）**：
   - 先把大方式改值写入 `BASIC`（母线/线路/变压器/发电机/负荷，按名字自动分派）；
   - 一次生成 **方案 1 + `作业_1`（大方式）+ `作业_2`（小方式）**，并把工程自带的 `*_0` 空模板克隆成 `*_1` / `*_2`，分别写入 9 张核心快照；
   - `myisamchk -r` 全量重建索引 + `-e -s` 校验；写前自动备份元表，写完自动起服务；
   - 打开 PSASP 选作业直接「计算」，不用先建作业再刷新。

6. **计算作业一键写入（`psasp_jobs.py`，菜单 4）**：
   - 静态安全：全网 N-1 + 自动配对全部同塔双回 N-2；
   - 三相短路：基于方案 → `作业_1`，ABC 全网母线，国标 GB/T 15544（C=1.1）；
   - 暂态稳定：总时长 + 故障线路/K% + 多段短路与切线序列；
   - 同时自动勾选「发电机功角」输出变量（每台机一行、参考机取 G0/平衡机），算完直接出功角曲线，不用再手动配「输出信息」；
   - 新工程缺 `sa_*` 表时用内置模板自动补齐，**不需要先在 PSASP 里点开一次静态安全分析**；
   - 写完自动 `myisamchk -r` 重建索引并 `-c` 校验，打开 PSASP 直接点“计算”即可。

---

## 目录结构

```text
psasp-course-toolkit/
├── docx_to_json.py                  # Word 题目半自动解析器（拖拽可用）
├── psasp_calc.py                    # 通用标幺值算参 + CSV/JSON 导出 + 蓝图生成
├── psasp_data.py                    # PSASP 7.4 MyISAM 直读直写核心 CLI
├── psasp_lf_jobs.py                 # 一键生成方案 1 + 大/小方式潮流作业与独立快照表
├── psasp_jobs.py                    # 一键写入 N-1/N-2、国标三相短路与暂态稳定故障作业
├── psasp_menu.py                    # 交互式菜单（可打包为 psasp-menu.exe）
├── slg_layout.py                    # 单线图布局辅助模块
├── 从Word生成JSON.bat                # Windows 拖拽 .docx 一键算参入口
├── 拖拽JSON到这里算参.bat            # Windows 拖拽 .json 一键算参入口
├── cases/
│   ├── 示例题目_DEMO.docx            # 完全虚构的脱敏示例任务书（可直接拖入体验并确认适用题型）
│   └── case_DEMO.json               # 虚构示例题目配置（不含任何真实学校题目）
├── output/
│   └── DEMO/                        # 示例运行输出（参数总表、CSV、改值 JSON、蓝图）
└── docs/
    ├── 极简速通操作手册（自动导入版）.md  # 面向同学的 5 步 1 页纸速通教程
    └── 完整接口与数据库文档.md            # 面向开发者与 AI Agent 的完整接口规范
```

---

## 下载（Windows 免安装版）

如果不安装 Python，可直接前往 **[GitHub Releases](https://github.com/CodexNewty/psasp-course-toolkit/releases)** 下载预编译的 Windows 可执行文件（不提交进 Git 仓库）：
- **`psasp-menu.exe`**：交互式菜单版（内嵌管理员权限清单，双击即用，适合绝大多数同学）
- **`psasp-data.exe`**：纯命令行版（适合批处理脚本与 AI Agent 自动化调用）
- **环境要求**：Windows 10/11 x64 + PSASP 7.4x，**无需安装 Python**；首次使用前需先用 PSASP 打开一次目标工程再关闭。

---

## 快速上手

### 1. 环境准备
- Windows 10/11 + PSASP 7.4x
- Python 3.8+（`psasp_data.py` / `psasp_menu.py` 核心读写**零第三方依赖**）
- 如需 Word 解析与绘制建模蓝图，安装可选依赖：
  ```bat
  pip install -r requirements.txt
  ```

### 2. 体验虚构示例（DEMO）
```bat
python psasp_calc.py cases/case_DEMO.json
```
执行后会在 `output/DEMO/` 下生成参数总表、7 份 CSV、大/小方式改值 JSON 与高清建模参考图。

### 3. 5 步完成自己的课程设计
详细步骤请直接阅读 👉 **[docs/极简速通操作手册（自动导入版）.md](docs/极简速通操作手册（自动导入版）.md)**：
1. 把题目 `.docx` 拖到 `psasp-menu.exe` 图标上（或菜单 `1`），生成 case JSON 与大/小方式改值 JSON；
2. 在 PSASP 7.4 中照着建模参考图搭空骨架（所有数值全留空），保存并关闭 PSASP；
3. 双击 `psasp-menu.exe` → 菜单 `2` 智能重命名（交流线含方向翻转与 `ID_No` 规范）；
4. 菜单 `3` 一键灌参：选大/小方式 JSON → 自动写入 BASIC 并生成 `方案 1 + 作业_1 + 作业_2`；打开 PSASP 依次选两个作业点「计算」（弹刷新时点「否」）；
5. 菜单 `4` 写入 N-1 / N-2 / 三相短路 / 暂稳作业，菜单 `5` 整理单线图标签，出图出报表。

---

## 自行打包 Windows 可执行文件（可选）

如需给未安装 Python 的同学使用，可用 PyInstaller 打包并发布到 GitHub Releases。
仓库自带 `build.ps1` 一键打包（会先跑单测、再出 `release\v<版本>\` + SHA256），手打命令如下：

```bat
pip install pyinstaller python-docx
pyinstaller --onefile --name psasp-data --hidden-import psasp_jobs --hidden-import psasp_lf_jobs --add-data "templates;templates" psasp_data.py
pyinstaller --onefile --uac-admin --name psasp-menu --paths . ^
  --hidden-import slg_layout --hidden-import psasp_jobs --hidden-import psasp_lf_jobs ^
  --hidden-import docx_to_json --hidden-import psasp_calc ^
  --collect-submodules docx --collect-data docx ^
  --exclude-module matplotlib --exclude-module PIL ^
  --add-data "templates;templates" psasp_menu.py
```

> `--exclude-module matplotlib` 是故意的：只影响“建模参考图”，不装 matplotlib 时菜单会提示跳过，其余功能不受影响，
> 这样 exe 能从 20+ MB 压到 15 MB 左右。

> `--add-data "templates;templates"` 不能省：菜单/命令行的「一键写入计算作业」在目标工程
> 从未打开过静态安全分析时，靠这三个内置空表结构（`sa_case` / `sa_overlimit` / `sa_outcase`）补齐。

---

## 面向 AI Agent / 自动化调用

本工具支持纯命令行非交互调用，详见 [docs/完整接口与数据库文档.md](docs/完整接口与数据库文档.md) 附录 B：
```bat
:: 1) 大方式写入 BASIC，并生成 方案 1 + 作业_1(大) + 作业_2(小) 与独立快照
python psasp_data.py --db "<工程目录>\db" lf-jobs ^
  --big output/DEMO/json/DEMO_大方式_改值.json ^
  --small output/DEMO/json/DEMO_小方式_改值.json --yes --stop-service

:: 2) 打开 PSASP 算完 作业_1 后，一键写入 N-1/N-2、国标三相短路与暂态稳定故障序列
net stop mysql_psasp
python psasp_jobs.py --db "<工程目录>\db" --case cases/case_DEMO.json --yes
net start mysql_psasp
```

---

## 版本记录

| 版本 | 日期 | 主要内容 |
|---|---|---|
| **v1.2.1** | 2026-12-04 | 修复「一键写入计算作业」`sc_case` 索引重建失败导致整批回滚；改用 `myisamchk -r` + `-c` |
| v1.2.0 | 2026-12-02 | 菜单重排为 1→5 主流程；新增「一键灌参 + 生成大/小方式潮流作业」（方案 1 + 作业_1 + 作业_2） |
| v1.1.2 | 2026-12-01 | Word 算参体验（拓扑图白底、抽头识别、任意两站故障）；交流线统一方向 + 规范 `ID_No` |
| v1.1.1 / v1.0.0 | 2026-11 | 首个公开版本与早期稳定版 |

详见 [Releases](https://github.com/CodexNewty/psasp-course-toolkit/releases)。

## 免责声明

- 本项目仅通过读写用户本地工程目录下的标准 MySQL 5.0 MyISAM 数据表（`.MYD`）来辅助个人电力系统课程设计的参数批量编辑与教学演示，**不涉及任何软件破解、反编译或绕过授权机制**，与 PSASP 官方及中国电力科学研究院无任何关联。
- 仓库内 `cases/case_DEMO.json` 为**完全虚构的示例数据**，不包含任何学校真实考题或学生作业。
- 写入数据库前请务必关闭 PSASP 并做好工程备份（工具也会在 `backups/` 目录自动备份）。

## License

[MIT License](LICENSE)
