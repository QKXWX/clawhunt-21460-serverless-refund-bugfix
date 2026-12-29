# Verifier

独立验收测试，按 [task.md](../task.md) 的公开契约做外部行为断言，不导入参考解的内部模块，也不依赖参考解的模块划分。

## 运行

在仓库根目录：

```powershell
python verifier\run.py --target workspace              # 初始状态：应失败（exit 1）
python verifier\run.py --target solution               # 参考解：应全部通过（exit 0）
python verifier\run.py --target verifier\alt_solution  # 替代实现：应全部通过（exit 0）
```

`run.py` 通过环境变量 `REFUNDS_TARGET_ROOT` 把目标目录传给独立的 `unittest` 子进程；每个目标重新导入 `refunds` 包，避免模块缓存串扰。`support.py` 仅通过目标的公开包接口使用 `handler`、`get_default_store` 和注入的 store，不导入参考解的 `validation` / `state_machine` / `storage` / `gateway` 等内部模块。

## 覆盖范围

- 空批次与正常 `create → confirm`、多笔部分退款；
- pending 预占额度、取消释放、满额/超额边界；
- 同一批次内与跨调用重试的 `event_id` 幂等；
- 已确认/已取消退款的非法迁移，失败事件 `event_id` 可复用；
- 已关闭、未支付、不存在订单与币种不匹配；
- 重复 `refund_id` 的新 `event_id` 创建冲突；
- `0`、负数、浮点、`bool`、字符串、`null` 金额；
- 坏 JSON、非对象 JSON、缺字段、未知 action、坏记录、缺失/非法 `messageId`；
- 失败项隔离、`batchItemFailures` 顺序与失败 `messageId` 去重；
- `confirm` / `cancel` payload 与已存退款不一致；
- 创建后订单被关闭/置为未支付时 `confirm` 失败、`cancel` 仍可释放；
- `claim_event` 异常隔离与重试；
- `put_refund` / `set_order_refunded` 第二次写入失败时的补偿回滚、claim 释放与重试；
- 默认 store 路径与跨调用持久化；
- 顶层 `event` / `Records` 校验、标识符空白规范化、额外字段忽略；
- 固定 seed 的随机混合批次与独立 oracle 的完整结果、最终 store 状态和已占用 `event_id` 集合比对。

## 替代正确实现

`alt_solution/refunds` 是单文件、类式结构的另一种正确实现：默认 store、校验、状态规则、批次处理和补偿都放在 `handler.py` 中，不共享参考解的任何模块。它通过同一套 18 个外部行为测试，证明 verifier 没有绑定某一种内部实现。

`test_verifier.py` 中的 `FaultyStore` 只用于注入可恢复的 claim/写入异常，验证公开契约要求的隔离、回滚和重试行为；它不是被测实现的一部分。
