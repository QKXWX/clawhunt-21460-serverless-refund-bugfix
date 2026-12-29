# 参考解说明

参考解把遗留的单体处理器拆成五层，公开入口与响应结构保持不变：

- `validation.py`：解析 body，校验字段、金额、币种和 action，并规范化标识符空白；
- `state_machine.py`：实现 `pending → confirmed` / `pending → cancelled` 状态机、订单可退款条件与累计额度规则；
- `storage.py`：幂等存储适配器，负责 `claim_event` / `release_event` 调用以及持久化失败时的补偿回滚；
- `gateway.py`：按输入顺序隔离单条失败、统计结果、生成 `refunds` / `orders` 快照与 `batchItemFailures`；
- `handler.py`：保持 `refunds.handler.handler(event, context=None)` 入口，优先使用 `context.store`。

`store.py` 提供线程安全的默认内存 store；`seed_order` 只用于本地演示和测试预置订单。

公开契约和验收要求见仓库根目录的 [task.md](../task.md)。在仓库根目录运行：

```powershell
python verifier\run.py --target solution
```
