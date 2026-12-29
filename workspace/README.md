# 初始 workspace

这是待修复的遗留实现。`refunds.handler.handler` 目前把所有逻辑放在一个同步函数里：它直接解析并信任每条 body，没有 `event_id` 幂等记录、没有退款状态机、没有累计退款额度校验，也没有单条失败隔离。基础测试只覆盖正常的“创建 → 确认”路径，因此初始状态可以通过这些回归测试，但会失败于根目录的独立 verifier。

```powershell
# 在 workspace 目录下
python -m unittest discover -s tests -v
python run_demo.py

# 复现坏记录导致整批中断（初始状态会抛出 JSON 解析异常）
python run_demo.py examples/mixed_failures_batch.json
```

`examples/refund_events_batch.json` 包含同一 `event_id` 的重复投递、重复创建同一 `refund_id` 和超额退款，可用于观察初始实现的错误累计。`examples/mixed_failures_batch.json` 包含坏 JSON、缺字段、未知 action、非法金额和非法币种，可用于观察单条坏记录中断整批。

公开入口、输入输出契约、状态机、幂等规则与验收要求见仓库根目录的 [task.md](../task.md)。初始状态运行 verifier 应失败，修复后应通过；不要修改 verifier 的断言。
