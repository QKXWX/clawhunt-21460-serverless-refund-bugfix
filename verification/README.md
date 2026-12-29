# 验证原始输出

- 环境：Windows 11 x64（Windows NT 10.0.26300.0），Python 3.12.14，无第三方依赖，离线运行。
- 记录日期：2026-12-29。
- 以下 `.txt` 文件是实际运行命令捕获的 stdout + stderr（合并流）；耗时数字随运行机器变化。
- 为保护本机隐私，仅将绝对路径替换为 `<repo>` / `<python>`，并将换行统一为 LF；其余输出保持原样。
- 命令、退出码、测试数量与结果摘要见 [exit_codes.json](exit_codes.json)。

| 文件 | 命令 | 退出码 | 测试数量 | 实际结果摘要 |
|---|---|---:|---:|---|
| [workspace_basic.txt](workspace_basic.txt) | `python -m unittest discover -s workspace/tests -t workspace -v` | 0 | 4 | `Ran 4 tests ... OK` |
| [workspace_verifier.txt](workspace_verifier.txt) | `python verifier/run.py --target workspace` | 1 | 18 | `Ran 18 tests`；`FAILED (failures=10, errors=6)`；2 passed |
| [solution_verifier.txt](solution_verifier.txt) | `python verifier/run.py --target solution` | 0 | 18 | `Ran 18 tests ... OK` |
| [alt_verifier.txt](alt_verifier.txt) | `python verifier/run.py --target verifier/alt_solution` | 0 | 18 | `Ran 18 tests ... OK` |
| [verify_all.txt](verify_all.txt) | `python scripts/verify_all.py` | 0 | — | 四项检查全部 PASS |

初始 workspace 的 verifier 失败是遗留实现真实缺陷的测试结果，用于证明任务有可测量的改进目标；不是运行环境、导入或语法错误。其中 10 个为断言失败，6 个为遗留实现直接抛出的解析/类型/业务/存储异常。参考解与结构不同的替代实现均通过同一套 18 项外部行为测试。

## 原始输出的脱敏说明

- 仅替换了本机仓库根目录、Python 解释器与标准库目录的绝对路径为 `<repo>` / `<python>`，并将换行统一为 LF。
- 测试名称、断言差异、异常类型与消息、耗时、通过/失败数量均未修改。
- `verify_all.txt` 由 `scripts/verify_all.py` 实际运行捕获；四项实际退出码为 `0`、`1`、`0`、`0`。
