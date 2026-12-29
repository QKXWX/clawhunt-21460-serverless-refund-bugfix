# Serverless 退款事件处理器缺陷修复基准题

这是一个中等难度的 Serverless 函数缺陷修复基准题，包含完整任务说明、带缺陷的初始工程、参考解、独立 verifier 和结构不同的替代正确实现。全部代码、文档与数据为原创/合成，只使用 Python 3.12 标准库与 `unittest`，零第三方依赖，可完全离线复现。

## 目录结构

```text
.
├── README.md                 # 仓库说明
├── task.md                   # 给候选人的完整任务说明
├── VERIFICATION.md           # 本地验证记录（命令、结果、覆盖范围）
├── SOURCES.md                # 来源与授权说明
├── LICENSE                   # MIT 许可证
├── .gitignore
├── scripts/
│   └── verify_all.py         # 一键复核四项预期结果
├── workspace/                # 初始工程（遗留缺陷实现 + 基础回归测试）
│   ├── refunds/              # handler.py / store.py / __init__.py
│   ├── examples/             # 合成退款事件批次
│   ├── tests/                # 基础回归测试（初始状态通过）
│   └── run_demo.py
├── solution/                 # 参考解（通过 verifier）
│   └── refunds/              # validation / state_machine / storage / gateway / handler / store
├── verifier/                 # 独立验收测试
│   ├── run.py                # 独立子进程运行 unittest
│   ├── support.py            # 独立 VerifierStore 与 oracle
│   ├── test_verifier.py      # 18 个行为测试
│   └── alt_solution/         # 单文件、类式结构的另一套正确实现
└── verification/             # 实际命令的原始输出与退出码
```

## 环境

- Python 3.12（已在 3.12.14 上验证）
- 不需要安装任何第三方依赖
- 不访问网络或外部服务
- 所有订单、退款、事件与测试样例均为合成数据

## 验证命令

在仓库根目录执行（使用 Python 3.12）：

```powershell
# 0. 一键复核四项预期结果（推荐）
python scripts\verify_all.py

# 1. 初始工程自带的基础回归测试（应通过）
python -m unittest discover -s workspace/tests -t workspace -v

# 2. 初始工程跑 verifier（应失败，体现待修复缺陷）
python verifier\run.py --target workspace

# 3. 参考解跑 verifier（应全部通过）
python verifier\run.py --target solution

# 4. 替代正确实现跑 verifier（应全部通过）
python verifier\run.py --target verifier\alt_solution
```

预期退出码依次为 `0`、`1`、`0`、`0`；`verify_all.py` 只有在四项全部符合预期时才返回 `0`。

## 设计要点

- **公开入口稳定**：`refunds.handler.handler(event, context=None)` 接收 SQS 风格批次事件，保留 `processed` / `duplicates` / `failed` / `refunds` / `orders` / `batchItemFailures` 响应结构。
- **幂等**：`event_id` 在同一 store 内只生效一次；批次内重复、跨调用重试与并发抢占（`claim_event` 返回 `False`）都按 `duplicate` 处理。
- **状态机**：`create` 产生 `pending`；只允许 `pending → confirmed` 或 `pending → cancelled`；终态不可再迁移。`cancel` 释放预占额度，`confirm` 不重复占用额度。
- **额度与校验**：`order.refunded_cents` 是 pending + confirmed 的预占总额；多笔部分退款累计不能超过 `paid_cents`；金额、币种、订单状态、订单存在性和退款字段一致性都严格校验。
- **部分失败**：单条坏记录、业务失败或 store 异常不会中断批次；失败项进入 `batchItemFailures`，失败事件不占用 `event_id`；claim 后的持久化失败会补偿回滚并释放 claim。
- **可测试性**：handler 使用 `context.store` 注入的存储；store 协议包含幂等查询/占用/释放、退款读写删除、订单额度更新。默认 `MemoryStore` 提供 `seed_order` 供本地测试预置订单。
- **反规避**：verifier 使用独立的 `VerifierStore`、独立 oracle、固定 seed 的随机混合批次，以及两种内部结构不同的正确实现；初始遗留实现无法通过。

## 来源与许可

全部代码、文档与合成数据为本单原创，采用 MIT 许可，版权归 QKXWX 所有。详见 [SOURCES.md](SOURCES.md) 与 [LICENSE](LICENSE)。
