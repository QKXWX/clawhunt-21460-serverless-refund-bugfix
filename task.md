# 任务：修复 Serverless 退款事件处理器的幂等、状态机与部分失败缺陷

## 背景与缺陷现象

`workspace/refunds` 是一个处理退款事件批次的 Serverless 函数。上游把 SQS 风格的批次事件交给 `refunds.handler.handler(event, context=None)`，每条记录包含一个 `event_id`、一个退款单 `refund_id`、一个订单 `order_id`、金额、币种和动作（`create` / `confirm` / `cancel`）。订单和退款状态通过可注入的 `store` 持久化。

这个实现最初只覆盖了“创建退款 → 确认退款”的正常路径。上线后，以下问题在重试、人工取消和混合批次中反复出现：

1. **重复投递导致重复退款**：平台至少投递一次。同一 `event_id` 在同一批次或跨调用重试时，`create` 会重复占用订单额度，`confirm` / `cancel` 会重复执行并重复计数。
2. **退款状态机缺失**：已取消的退款仍可被确认，已确认的退款还能再次确认或取消；重复创建同一个 `refund_id` 会覆盖原退款并再次累计；已关闭（`closed`）或未支付（`unpaid`）订单仍能创建或确认退款；确认/取消时的事件金额、订单、币种与已存在退款不一致也不会被拒绝。
3. **金额、币种和订单校验缺失**：负数、`0`、浮点数、布尔值、字符串等非法金额会被接受；多笔部分退款累计可以超过订单的 `paid_cents`；订单不存在、订单币种与事件币种不一致时仍会创建退款。
4. **单条失败中断整批**：坏 JSON、缺字段、未知 action、非法金额或业务失败会直接抛异常，批次中后面的合法记录无法处理，也不会返回 `batchItemFailures`。失败事件还可能被错误地当成已处理。

### 复现步骤

在仓库根目录运行初始 workspace 的演示（使用合成订单和合成事件）：

```powershell
python workspace/run_demo.py
python workspace/run_demo.py workspace/examples/mixed_failures_batch.json
```

- 第一个批次包含同一 `event_id` 的重复创建、同一 `refund_id` 的重复创建和一笔超额退款。初始实现会输出 `processed=6`、`duplicates=0`、`failed=0`，订单 `refunded_cents` 被累计到 `10700`（订单只支付了 `5000`），且 `demo-rf-1` 仍为 `pending`。修复后应输出 `processed=4`、`duplicates=1`、`failed=1`，订单 `refunded_cents=5000`，`demo-rf-1` 与 `demo-rf-3` 均为 `confirmed`，`batchItemFailures` 为 `[{"itemIdentifier":"demo-msg-4"}]`。
- 第二个批次包含坏 JSON、缺字段、未知 action、负金额和非法币种。初始实现会在坏 JSON 处抛出 `json.decoder.JSONDecodeError` 并中断整批。修复后应输出 `processed=2`、`failed=5`，`batchItemFailures` 依次包含 `mix-msg-2` 到 `mix-msg-6`。

基础回归测试只覆盖正常的“创建 → 确认”路径，因此在初始 workspace 上应通过：

```powershell
python -m unittest discover -s workspace/tests -t workspace -v
```

初始 workspace 运行独立 verifier 应失败；修复后应通过全部用例。verifier 的断言不能修改。

## 公开入口与依赖注入

`refunds` 包必须提供入口：

```python
def handler(event: dict, context: object | None = None) -> dict: ...
```

以下两种导入方式都应可用：

```python
from refunds import handler
from refunds.handler import handler
```

`event` 是 SQS 风格批次事件，见“输入契约”。`context` 是可选的上下文对象：

- 若 `context` 存在且 `context.store` 不为 `None`，**必须**使用该 store 完成所有读取、幂等和持久化；
- 若 `context` 为 `None`、没有 `store` 属性或 `store is None`，使用包内默认内存 store（同一进程内跨调用保持状态）；
- 不允许把退款/订单业务状态保存在模块全局字典里而绕过注入的 store。

`refunds` 包同时保留以下本地测试辅助接口（workspace 已提供，verifier 会通过公开接口使用）：

```python
from refunds import MemoryStore, get_default_store

store = MemoryStore()
store.seed_order({
    "order_id": "ord-1",
    "paid_cents": 5000,
    "refunded_cents": 0,   # 可省略，默认 0
    "currency": "CNY",
    "status": "paid",
})
default_store = get_default_store()
```

`seed_order(order)` 只用于演示/测试预置订单，handler 不应调用它。它接受规范订单快照，校验 `order_id`、`paid_cents`、`refunded_cents`、`currency`、`status` 后写入或覆盖对应订单。

## 输入契约

```json
{
  "Records": [
    {
      "messageId": "msg-001",
      "body": "{\"event_id\":\"evt-1\",\"refund_id\":\"rf-1\",\"order_id\":\"ord-1\",\"amount_cents\":1200,\"currency\":\"CNY\",\"action\":\"create\"}"
    }
  ]
}
```

### 批次与记录

- `event` 必须是 `dict`，否则抛出 `ValueError`。
- `Records` 缺失或为 `[]` 时视为空批次，返回全零结果和空映射；`Records` 存在但不是 `list` 时抛出 `ValueError`。
- 额外的顶层字段忽略。
- 每条 record 必须是 `dict`；否则该条计为失败。
- `messageId` 必须是非空字符串（去除首尾空白后仍非空）；否则该条计为失败。输出 `batchItemFailures` 时保留原始字符串，不自动 trim。
- `body` 必须是字符串，且能被 `json.loads` 解析为 JSON 对象（`dict`）。解析失败、不是对象或 `body` 不是字符串，都按该条失败处理。
- record 的额外字段忽略。

### body 字段

`body` 必须包含以下字段；缺少、类型错误或取值非法都按该条失败处理：

| 字段 | 要求 |
|---|---|
| `event_id` | 非空字符串；去除首尾空白后使用 |
| `refund_id` | 非空字符串；去除首尾空白后使用 |
| `order_id` | 非空字符串；去除首尾空白后使用 |
| `amount_cents` | 正整数（`int` 且 `> 0`）；`bool` 不算整数，`0`、负数、浮点数、字符串、`null` 均非法 |
| `currency` | 恰好 3 个大写 ASCII 字母（如 `CNY`、`USD`）；不自动 trim 或转换大小写 |
| `action` | 只能是 `"create"`、`"confirm"`、`"cancel"`，区分大小写 |

body 的额外字段忽略。没有 `occurred_at` 字段；时间戳不在本题契约内。

### 订单与退款快照

store 中的订单快照形状：

```python
{
    "order_id": str,
    "paid_cents": int,          # 正整数
    "refunded_cents": int,      # 0 <= refunded_cents <= paid_cents
    "currency": str,            # 3 个大写 ASCII 字母
    "status": "paid" | "closed" | "unpaid",
}
```

store 中的退款快照形状：

```python
{
    "refund_id": str,
    "order_id": str,
    "amount_cents": int,        # 正整数
    "currency": str,            # 3 个大写 ASCII 字母
    "status": "pending" | "confirmed" | "cancelled",
}
```

`order.refunded_cents` 表示**已预占的退款额度**，包含 `pending` 和 `confirmed` 的退款，不包含 `cancelled` 的退款。因此多个 `pending` 退款也不能让预占总额超过 `paid_cents`。`order.status` 表示订单支付状态，handler 不会把它自动改成 `closed` 或 `unpaid`；即使全额退款，订单状态仍保持原值。

## 退款状态机与额度规则

合法迁移只有：

```text
create  → pending
pending --confirm--> confirmed
pending --cancel---> cancelled
```

`confirmed` 和 `cancelled` 是终态，不能再执行 `confirm` 或 `cancel`。任何不在上述路径上的迁移都是业务失败。

### create

必须同时满足：

1. 订单存在；
2. 订单 `status == "paid"`；
3. 订单 `currency` 与事件 `currency` 相等；
4. 该 `refund_id` 尚无退款记录；
5. `order.refunded_cents + amount_cents <= order.paid_cents`（允许刚好等于 `paid_cents`）。

成功后：

- 写入一条 `status="pending"` 的退款，字段来自当前事件；
- 订单 `refunded_cents` 增加 `amount_cents`；
- 订单状态不变。

注意：如果同一 `event_id` 已经成功处理过，重投递的 `create` 会在幂等判定处作为 `duplicate` 处理，不会走到“退款已存在”的业务检查；但如果使用**新的 `event_id`** 再次 `create` 一个已存在的 `refund_id`，这是业务冲突，必须计为失败，不能覆盖原退款，也不能再次增加订单额度。

### confirm

必须同时满足：

1. 订单存在；
2. 订单 `status == "paid"`（确认时仍需为已支付；创建后订单被关闭/置为未支付则确认失败）；
3. 订单 `currency` 与事件 `currency` 相等；
4. 退款存在；
5. 退款的 `order_id`、`amount_cents`、`currency` 与当前事件完全一致；
6. 退款 `status == "pending"`。

成功后：

- 退款状态变为 `confirmed`；
- 订单 `refunded_cents` 不变（该额度在 `create` 时已经预占）；
- 订单状态不变。

### cancel

必须同时满足：

1. 订单存在；
2. 退款存在；
3. 退款的 `order_id`、`amount_cents`、`currency` 与当前事件完全一致；
4. 退款 `status == "pending"`；
5. 订单 `refunded_cents >= amount_cents`（保证释放后不会为负）。

成功后：

- 退款状态变为 `cancelled`；
- 订单 `refunded_cents` 减少 `amount_cents`；
- 订单状态不变。

`cancel` 是释放预占额度：**不要求**订单当前仍为 `paid`，也不重新检查订单 `currency`；即使订单后来变成 `closed` 或 `unpaid`，只要订单存在、退款字段匹配、状态为 `pending` 且预占额度足够，仍应允许取消。订单不存在则失败。

### 其他业务失败

以下情况均计为失败，且不修改任何退款或订单状态：

- 订单不存在（`create` / `confirm` / `cancel`）；
- `create` / `confirm` 时订单不是 `paid`，或订单币种与事件币种不一致；
- `create` 时 `refund_id` 已存在（使用新的 `event_id`）；
- `create` 时累计预占额度会超过 `paid_cents`；
- `confirm` / `cancel` 时退款不存在；
- `confirm` / `cancel` 时事件中的 `order_id`、`amount_cents`、`currency` 与已存退款不一致；
- `confirm` / `cancel` 时退款不是 `pending`（包括终态再次操作）；
- `cancel` 时订单预占额度小于退款金额；
- 未知 action（但未知 action 通常已在格式校验阶段失败）。

## 幂等规则与处理顺序

`event_id` 是同一 store 内的幂等键。同一 store 跨调用共享已处理事件集合；不同 store 相互隔离。每条记录按输入顺序独立处理，必须遵循以下语义顺序：

1. **格式校验**：校验 record、`messageId`、`body` 和 body 字段。任何格式/字段非法都计为 `failed`，不占用 `event_id`，继续下一条。
2. **重复预检查**：格式合法后，先查 `store.is_event_claimed(event_id)`。若已占用，计为 `duplicates`，直接跳过后续业务校验和状态修改，不作为失败项。因此，成功事件的合法重投递（即使 payload 变化，或原退款已进入终态）仍是 `duplicate`。
3. **业务校验**：未占用时读取订单/退款并校验状态机与额度规则。业务失败计为 `failed`，**不得**占用 `event_id`，继续下一条。
4. **占用幂等键**：业务校验通过后调用 `store.claim_event(event_id)`。返回 `True` 才继续持久化；返回 `False` 说明被并发/其他调用抢先占用，计为 `duplicates`，不得释放该 claim，也不得修改状态。
5. **持久化与补偿**：写入退款和订单预占额度。若持久化步骤抛异常，必须回滚本次已完成的退款/订单写入，并调用 `store.release_event(event_id)` 释放本次 claim；该条计为 `failed`，继续下一条。store 恢复后，同一个 `event_id` 的重试应能正常处理。

补充规则：

- 格式非法的重投递始终是 `failed`，即使其 `event_id` 已经被成功事件占用；格式校验先于重复判定。
- 业务失败或格式失败的事件不占用 `event_id`，因此之后可以用同一 `event_id` 携带不同（合法）payload 重新处理。
- `is_event_claimed` 只是预检查；最终以 `claim_event` 的返回值为准。`claim_event` 必须原子。
- 若 `claim_event` 返回 `False`，不能调用 `release_event`，否则可能释放其他调用已占用的键。
- 重复记录仍计入 `duplicates`，不计入 `failed`，也不进入 `batchItemFailures`。
- 事件处理失败不应导致整批抛异常。除顶层 `event` 非 dict、`Records` 非 list 抛出 `ValueError` 外，任何单条错误都必须被隔离。
- 回滚和释放按“尽力而为”处理：若补偿写入或 `release_event` 本身也抛出异常，该条仍计为 `failed` 并继续处理后续记录；在 store 恢复且 claim 已成功释放的情况下，同一 `event_id` 的重试应能成功。

## Store 协议

handler 只通过以下协议方法访问存储；verifier 会注入自己的 store 实现。`workspace/refunds/store.py` 的 `MemoryStore` 已实现该协议，可继续复用或重写，但方法语义必须一致：

```python
class Store:
    def is_event_claimed(self, event_id: str) -> bool: ...

    def claim_event(self, event_id: str) -> bool: ...

    def release_event(self, event_id: str) -> None: ...

    def get_order(self, order_id: str) -> dict | None: ...

    def get_refund(self, refund_id: str) -> dict | None: ...

    def put_refund(self, refund: dict) -> None: ...

    def delete_refund(self, refund_id: str) -> None: ...

    def set_order_refunded(self, order_id: str, refunded_cents: int) -> None: ...
```

语义：

- `is_event_claimed(event_id)`：只读查询，返回该 `event_id` 是否已被占用；不得修改状态。
- `claim_event(event_id)`：原子占用。首次占用返回 `True`；已占用返回 `False` 且不做任何修改。
- `release_event(event_id)`：删除该 `event_id` 的占用；若不存在则无操作。
- `get_order(order_id)` / `get_refund(refund_id)`：返回快照副本；不存在返回 `None`。
- `put_refund(refund)`：按 `refund["refund_id"]` 插入或替换退款快照。
- `delete_refund(refund_id)`：删除退款；不存在则无操作。用于新建退款失败时的回滚。
- `set_order_refunded(order_id, refunded_cents)`：更新已存在订单的 `refunded_cents`；订单不存在时抛出 `KeyError`。
- store 是低层持久化原语，不负责业务校验，也不保证业务不变量；handler 必须保证。
- store 的任意方法都可能抛出异常（例如临时存储故障）。handler 必须把异常限制在当前记录内，并按上面的幂等/补偿规则处理。

## 输出契约

```python
{
    "processed": int,       # 本次调用中首次成功处理（占用并持久化）的记录数
    "duplicates": int,      # 格式合法但 event_id 已被占用的记录数
    "failed": int,          # 格式、业务或 store 失败导致未处理的记录数
    "refunds": {refund_id: refund_snapshot},
    "orders": {order_id: order_snapshot},
    "batchItemFailures": [{"itemIdentifier": message_id}],
}
```

- `processed + duplicates + failed == len(Records)`。
- `refunds`：本次调用中，被**成功处理或判定为 duplicate** 的合法事件所引用的 `refund_id` 的当前快照；取调用结束时的 store 状态。只出现在失败记录中的 `refund_id` 不加入；store 中不存在或读取失败的快照省略。
- `orders`：同上，针对合法事件引用的 `order_id` 的当前快照。只出现在失败记录中的订单不加入。
- 同一实体在一次调用中被多条合法事件引用时只输出一个最终快照；重复事件引用的 payload 可能与已处理事件不同，若引用的实体不存在，该实体不写入响应，但该条仍计为 `duplicate`。
- `batchItemFailures`：每条失败记录对应的 `{"itemIdentifier": messageId}`，按首次失败顺序排列；相同 `messageId` 只出现一次。缺少、空白或非字符串 `messageId` 的记录仍计入 `failed`，但无法加入该列表。格式非法但 `messageId` 合法的记录照常加入。
- 响应快照是 store 返回的完整快照副本，至少包含上文规定的字段。

### 响应示例

假设订单 `ord-ex` 为 `paid_cents=1000`、`refunded_cents=0`、`currency=CNY`、`status=paid`，输入四条记录：

1. `msg-1`：`create`，`event_id=e1`，`refund_id=rf-1`，金额 600；
2. `msg-2`：`create`，`event_id=e2`，`refund_id=rf-2`，金额 500；
3. `msg-3`：再次 `create`，`event_id=e1`，`refund_id=rf-1`，金额 600；
4. `msg-4`：`confirm`，`event_id=e3`，`refund_id=rf-1`，金额 600。

预期响应：

```json
{
  "processed": 2,
  "duplicates": 1,
  "failed": 1,
  "refunds": {
    "rf-1": {
      "refund_id": "rf-1",
      "order_id": "ord-ex",
      "amount_cents": 600,
      "currency": "CNY",
      "status": "confirmed"
    }
  },
  "orders": {
    "ord-ex": {
      "order_id": "ord-ex",
      "paid_cents": 1000,
      "refunded_cents": 600,
      "currency": "CNY",
      "status": "paid"
    }
  },
  "batchItemFailures": [{"itemIdentifier": "msg-2"}]
}
```

## 验收标准

1. 公开入口、输入/输出结构和基础 `create → confirm` 行为兼容；基础回归测试继续通过。
2. 同一 `event_id` 在批次内、跨调用、重试时只生效一次；合法重复记录计入 `duplicates`，不重复修改状态、不进入 `batchItemFailures`。
3. 合法状态机：`pending` 只能确认或取消一次；终态不可再迁移；已关闭/未支付订单不能创建或确认退款；取消可释放预占额度。
4. 部分退款累计不超过 `paid_cents`；非法金额（含 `bool`、`0`、负数、浮点、字符串、`null`）、非法币种、缺失订单、币种不匹配和重复 `refund_id` 创建都被拒绝且不修改状态。
5. 坏 JSON、缺字段、未知 action、坏记录、坏 `messageId`、store 异常等单条失败被隔离，合法记录继续处理，失败项按规则进入 `batchItemFailures`。
6. 失败事件不占用 `event_id`；claim 后的持久化失败会回滚并释放 claim，重试可成功。
7. `context.store` 注入和默认 store 路径都正确；不同 store 相互隔离；`claim_event` 返回 `False` 时按 duplicate 处理。
8. 参考解和结构不同的替代正确实现通过 verifier；初始 workspace 的 verifier 失败是真实缺陷导致的断言失败或异常，不是导入/语法错误。
9. 只使用 Python 3.12 标准库（含 `unittest`），完全离线；随机测试使用固定 seed 的 `random.Random`。

## 修复时须保持的原功能

- 入口仍是 `refunds.handler.handler(event, context=None)`；同时保留 `from refunds import handler` 的用法。
- 正常 `create → confirm` 流程：创建后为 `pending`，确认后为 `confirmed`，订单 `refunded_cents` 为已确认/已预占的金额。
- 响应键仍为 `processed`、`duplicates`、`failed`、`refunds`、`orders`、`batchItemFailures`。
- 优先使用 `context.store`；`context` 缺失时使用默认内存 store，且默认 store 跨调用保持状态。
- `workspace/tests` 中的基础回归测试必须继续通过，不要删除或弱化它们。
- 保留 `refunds.MemoryStore`、`refunds.get_default_store`、`MemoryStore.seed_order` 这些本地运行/测试接口；保留 `workspace/examples` 中的合成批次可运行。
- 不要修改 `verifier/` 的断言或通过硬编码示例、跳过校验来规避。

## 本地运行

在仓库根目录执行（Python 3.12）：

```powershell
# 基础回归测试：初始状态和修复后都应通过
python -m unittest discover -s workspace/tests -t workspace -v

# 初始 workspace：应失败（真实缺陷用例失败）
python verifier/run.py --target workspace

# 参考解：应全部通过
python verifier/run.py --target solution

# 结构不同的替代正确实现：应全部通过
python verifier/run.py --target verifier/alt_solution

# 一键复核四项预期结果
python scripts/verify_all.py
```

本地演示：

```powershell
python workspace/run_demo.py
python workspace/run_demo.py workspace/examples/mixed_failures_batch.json
```

## 约束

- Python 3.12；只使用标准库（含 `unittest`），不引入第三方依赖。
- 完全离线，不访问网络、云服务、真实 SQS 或外部数据库。
- 所有订单、退款、事件和测试数据必须为合成数据；不包含真实个人信息、生产数据、密钥或 token。
- 保持代码可读、可测试，建议按校验、状态机、幂等存储适配、批次/响应映射分层；内部模块划分不限，但必须满足公开契约。
- 不要发布、提交或推送本仓库到任何远程；本地完成即可。
