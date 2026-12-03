# v1.2.1（2026-12-03）— 修复「一键写入计算作业」回滚、短路作业写不进去

## 现象

菜单 `4) 一键写入计算作业` 在已有作业的工程上复写时，索引重建阶段报：

```
[x] 作业写入出错，正在自动回滚全部表：sc_case 索引重建失败:
myisamchk.exe: error: Record at pos: 0 is not remove-marked
myisamchk.exe: error: record delete-link-chain corrupted
myisamchk.exe: error: Quick-recover aborted; Run recovery without switch 'q'
```

整批回滚后，**三相短路 `作业1` 没有写进工程**（N-1/N-2 与暂稳也一起被回滚）。

## 原因

作业表（`sa_case` / `sc_case` / `st_case` …）是**整表重写** `.MYD` 的。工程里原有的 `.MYI`
可能还留着 PSASP 自己产生的删除链（旧作业被删过）。`myisamchk -rq` 的快速恢复会顺着这条
旧删除链去核对记录 0，发现它已经是有效记录而不是删除标记，于是直接中止——
这正是 myisamchk 提示「Run recovery without switch 'q'」的原因。

## 修复

- 所有作业表改用 **`myisamchk -r` 全量重建**（不依赖旧删除链），重建后再跑 **`-c` 校验**；
- 任一表重建或校验失败仍走原来的「全部回滚 + 保留备份」逻辑，不会写半截；
- 注释与文档统一说明：整表重写 `.MYD` 后必须用 `-r`，`-rq` 只适合数据文件未被重写的情况；
- `psasp_lf_jobs.py` 本就是 `-r`，这次把两处口径对齐。

## 验证

- B1_2 工程副本连续写两次：`run_jobs(...) rc=0 / rc=0`，第二次复写不再回滚；
- 写入后 `sc_case` = 1 行 `作业1`、`sc_calcon` = 1 行、`sa_case` = 2 行、`st_case` = 2 行；
- 7 张作业表（sa_case / sa_overlimit / sa_outcase / sc_case / sc_calcon / st_case / st_fault）
  逐张 `myisamchk -c` 全部 OK；
- 单测 24 项全绿。

## 升级建议

直接替换 `psasp-menu.exe` / `psasp-data.exe`。已回滚过的工程数据没有被破坏，
重新跑一次菜单 `4` 即可把短路、N-1/N-2、暂稳作业补写进去。

## SHA-256 校验值

```text
947e88f2c739eef3e8f4b251edddb39e0e4d25f61e515ce6718f08bea3b0646a  psasp-menu.exe
043e36b9449b9c12162f686b8b602e2a9c9023d6158080614deacd72179ec3f3  psasp-data.exe
```
