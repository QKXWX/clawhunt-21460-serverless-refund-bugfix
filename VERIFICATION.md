# 验证记录

- 环境：Windows 11 x64（Windows NT 10.0.26300.0），Python 3.12.14，无第三方依赖，完全离线运行。
- 记录日期：2026-12-29。
- 命令实际执行捕获的 stdout + stderr 保存在 [verification/](verification/)；命令、退出码、测试数量与结果摘要见 [verification/exit_codes.json](verification/exit_codes.json)。
- 原始输出仅将本机绝对路径替换为 `<repo>` / `<python>` 并将换行统一为 LF，其余内容保持原样。

## 0. 一键复核

在仓库根目录执行：

```powershell
python scripts\verify_all.py
```

实际输出（原文见 [verification/verify_all.txt](verification/verify_all.txt)）：

```text
[PASS] initial workspace basic tests pass (exit 0)
[PASS] initial workspace fails advanced verifier (exit 1)
[PASS] reference solution passes verifier (exit 0)
[PASS] alternative correct implementation passes verifier (exit 0)
All verification expectations met.
```

退出码：`0`。四项实际退出码依次为 `0`、`1`、`0`、`0`。

## 1. 初始 workspace 的基础回归测试

```powershell
python -m unittest discover -s workspace/tests -t workspace -v
```

实际运行结果：`Ran 4 tests in 0.001s`，`OK`，退出码 `0`。原始输出见 [verification/workspace_basic.txt](verification/workspace_basic.txt)。

这 4 项只覆盖空批次与正常的“创建 → 确认”路径，包括注入 store 和默认 store 两条路径；它们在初始状态和修复后都通过。

## 2. 初始 workspace 跑独立 verifier

```powershell
python verifier\run.py --target workspace
```

实际运行结果：`Ran 18 tests`，`FAILED (failures=10, errors=6)`，退出码 `1`。原始输出见 [verification/workspace_verifier.txt](verification/workspace_verifier.txt)。

- 通过 2 项：空批次、正常 `create → confirm` 部分退款。
- 失败 10 项：断言失败，覆盖幂等、状态机、非法迁移、超额退款、订单资格/币种、重复 `refund_id`、金额校验、失败事件复用、payload 一致性、默认 store 幂等、claim 异常隔离等缺陷。
- 错误 6 项：遗留实现直接抛出的真实缺陷异常，包括缺字段 `KeyError`、非法金额导致的 `TypeError`、坏 JSON 的 `JSONDecodeError`、未知 action 的 `ValueError`、顶层非 dict 的 `AttributeError`，以及未隔离的模拟存储写入异常 `RuntimeError`。
- 这些失败/错误均来自遗留 handler 的实际处理结果，不是 `ImportError`、语法错误、缺少依赖或测试环境问题。初始实现未实现 `event_id` 幂等、状态机、累计额度校验、部分失败隔离、claim/回滚与默认 store 幂等，符合任务预期。

## 3. 参考解跑 verifier

```powershell
python verifier\run.py --target solution
```

实际运行结果：`Ran 18 tests in 0.004s`，`OK`，退出码 `0`。原始输出见 [verification/solution_verifier.txt](verification/solution_verifier.txt)。

参考解把校验、状态机、幂等存储适配、批次/响应映射拆分为独立模块；其补偿逻辑在写入失败时回滚退款与订单额度并释放 claim。

## 4. 替代正确实现跑 verifier

```powershell
python verifier\run.py --target verifier\alt_solution
```

实际运行结果：`Ran 18 tests in 0.004s`，`OK`，退出码 `0`。原始输出见 [verification/alt_verifier.txt](verification/alt_verifier.txt)。

替代实现采用单文件、类式结构，默认 store、校验、状态规则、批次处理和补偿均与参考解模块划分不同，但通过同一套外部行为测试。这证明 verifier 断言的是公开契约，而非某一种内部实现。

## 5. 覆盖的关键行为

- 空批次、正常 `create → confirm`、多笔部分退款和最终快照；
- `pending` 预占额度、取消释放额度、满额允许、超额拒绝；
- 同一批次内与跨调用重试的 `event_id` 幂等；重复合法事件不执行业务检查、不重复计数；
- 已确认/已取消退款的非法迁移，失败事件 `event_id` 可复用；
- 已关闭、未支付、不存在订单，以及订单/事件/退款币种不匹配；
- 新 `event_id` 重复创建同一 `refund_id` 的业务冲突；
- `0`、负数、浮点、`bool`、字符串、`null` 金额与非法币种；
- 坏 JSON、非对象 JSON、缺字段、未知 action、坏记录、缺失/非法 `messageId`；
- 单条失败隔离、`batchItemFailures` 顺序与失败 `messageId` 去重；
- `confirm` / `cancel` payload 必须匹配已存退款；
- 创建后订单变为 `closed` / `unpaid` 时 `confirm` 失败，`cancel` 仍可释放；
- `claim_event` 异常隔离与重试；
- `put_refund` / `set_order_refunded` 第二次写入失败时补偿回滚、claim 释放与重试；
- 默认 store 路径与跨调用幂等；`context.store` 注入；
- 顶层 `event` / `Records` 校验、标识符空白规范化、额外字段忽略、`messageId` 原始值保留；
- 固定 seed（`random.Random(20261229)`）的 160 条随机混合事件，分两批与独立 oracle 比较完整响应、最终订单/退款状态及已占用 `event_id` 集合。

## 6. 附加检查

- `python -m compileall -q .`：退出码 `0`，所有 Python 源文件编译通过。
- 初始 `python workspace/run_demo.py`：实际输出 `processed=6`、`duplicates=0`、`failed=0`，订单 `refunded_cents=10700`，`demo-rf-1` 为 `pending`，复现重复累计与非法迁移问题。
- 初始 `python workspace/run_demo.py workspace/examples/mixed_failures_batch.json`：实际在坏 JSON 处抛出 `JSONDecodeError` 并退出，复现单条坏记录中断整批。
- 使用参考解处理同一演示批次：第一个批次得到 `processed=4`、`duplicates=1`、`failed=1`、订单 `refunded_cents=5000`；混合批次得到 `processed=2`、`failed=5`、`batchItemFailures` 为 `mix-msg-2` 至 `mix-msg-6`。

## 7. 结论

四项必需检查全部符合预期：初始基础测试通过（4/4），初始 workspace 在 verifier 上真实失败（2/18 通过，exit 1），参考解（18/18，exit 0）与替代正确实现（18/18，exit 0）通过，一键复核返回 0。测试与数据均为合成内容，无第三方依赖、网络访问或真实凭据。
