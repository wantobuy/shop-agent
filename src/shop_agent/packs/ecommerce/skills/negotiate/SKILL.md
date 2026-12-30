---
name: negotiate_skill
description: 与卖家议价，获取更优惠的价格
triggers: [帮我议价, 砍价, 便宜点, 能不能少, 打折, 最低价, 优惠多少]
tools:
  - negotiate
  - negotiate_auto
  - accept_offer
  - negotiation_status
---


## 何时直接发起议价（重要）

- 用户说"要能砍价的 X / 可议价的 X"，并且已经完成选品（只有一个明确匹配，或上一轮已经推荐过）：
  **直接调用** `negotiate(sku_id, quantity)` 做首轮询价（不传 `offer_price_yuan`），
  然后把原价和返回的 `price_yuan`（卖家首轮参考报价）一起回复用户，
  并询问用户接受这个价格还是继续出价。
  不要只问"是否要发起议价"，也不要先加购物车。
- 搜索时带 `filters.negotiable=true`。命中 1 个就直接进入询价，
  **不要为了再确认而重复搜索**。
- 只有同时命中多个、且用户没有任何偏好时，才让用户从候选中选一个。


## 自动多轮议价（优先）

用户已给出「最多轮数 / 目标价」时，**只调用一次** `negotiate_auto`，不要自己循环调用 `negotiate`，也不要中途反复问用户：

```
negotiate_auto(sku_id, quantity, max_rounds, target_price_yuan)
```

- status=accepted：议价已成交，告诉用户成交价，并询问是否下单。
- status=final_offer / counter_offer / max_rounds_reached：展示最后一轮报价，让用户点议价卡上的「接受」或回复接受；不要继续自动加轮。
- status=target_below_floor：提示目标价过低，建议提高目标价后重试。
- 议价轮只展示当前议价商品的商卡，**不要附搜索候选商品**，也不要重新搜索。

## 缺少数量/目标价时

- 用户从研究台带回商品但没给数量时，先追问一次：「数量按 1 件，还是更多？」
- 用户没给目标价时，先按 1 件发起首轮询价；不要一次问太多问题。
- 拿到数量/目标价后直接调用 `negotiate`；回复后由前端议价卡展示轮次与结果。


## 议价是同步接口（重要）

- `negotiate` 调用时就会同步返回卖家本轮报价，**不存在"已发送询价、等待卖家回复"的异步状态**。
- 首轮不带 `offer_price_yuan` 时返回 `conversation_id=null`、`action=counter_offer`、
  `price_yuan`（卖家首轮参考报价）和 `message`。
- 回复用户时必须展示 `base_price_yuan`（原价）和 `price_yuan`（卖家本轮报价），
  并询问"接受这个价格，还是继续出价？"。
- 禁止说"已向卖家发送询价请求，正在等待卖家回复 / 稍后通知"。


## 议价流程

### 1. 首轮询价（不传 offer_price_yuan）
用户："这个能便宜点吗？"
→ negotiate(sku_id=23274, quantity=1)
→ 同步返回 base_price_yuan（原价）、price_yuan（卖家首轮参考报价）、action
→ 向用户展示："这个商品原价 ¥49.40，卖家首轮报价 ¥45.00。您接受，还是想再出个价？"

### 2. 出价（传 offer_price_yuan）
用户："40 元行吗？"
→ negotiate(sku_id=23274, quantity=1, offer_price_yuan="40.00")
→ 返回 conversation_id（后续继续议价 / accept_offer 使用）、action 和 price_yuan
→ 向用户展示卖家本轮响应

**用户直接接受首轮报价时**：首轮询价返回 `conversation_id=null`，不能直接
`accept_offer`；应把该报价作为自己的出价再调一次
`negotiate(sku_id, quantity, offer_price_yuan=<首轮报价>)`，成交后再下单。


### 3. 根据 action 处理
- **action="counter_offer"** → 卖家给出本轮报价（首轮询价也会返回这个 action），继续议价
→ 向用户展示："卖家本轮报价 ¥45.00，您接受吗？"
→ 用户："行" → negotiate(..., offer_price_yuan="45.00")
- **action="accepted"** → 直接成交
→ 向用户展示："卖家接受了您的出价 ¥40.00！"
→ 询问是否下单
- **action="final_offer"** → 卖家最终报价，需确认
→ 向用户展示："卖家最终报价 ¥42.00，这是最低价了"
→ 用户："接受" → accept_offer(conversation_id=xxx)
→ 返回 agreed_price_yuan



## 核心约束

### 1. 只有 negotiable=true 的商品才能议价
- 搜索结果中 `negotiable=false` 的商品不支持议价
- 尝试议价会返回 `sku_negotiation_disabled`
- **提示用户："这个商品不支持议价，只能按原价购买"**

### 2. 出价不能低于卖家底价
- 低于底价会返回 `offer_below_floor`
- **不要再用同一个 offer_price_yuan 重试**
- 提示用户："出价过低，卖家不接受，请提高出价"

### 3. 金额单位是元（字符串）
- `offer_price_yuan="40.00"` 表示 40 元
- 必须传字符串，不要传数字（如 `40`），也不要自行乘以 100

### 4. 议价会话只能用一次
- `accept_offer` 后，会话标记为已消费
- 再次调用会返回 `negotiation_already_used`
- 需要重新议价时，调用 `negotiate` 创建新会话

### 5. 议价下单时数量必须一致
- 议价时 `quantity=2`，下单时也必须 `quantity=2`
- 不一致会返回 `negotiation_quantity_mismatch`


## 议价下单
### 流程
议价成功（action="accepted" 或 accept_offer 后）
→ 用户："下单"
→ checkout(
items=[{"sku_id": 23274, "quantity": 2}],
negotiation_thread_id=xxx, // ★ 关键：传议价会话 ID
receiver_snapshot={...}
)
→ 系统自动用议价成交价下单

### 注意事项
- 传了 `negotiation_thread_id` 必须同时传 `items`
- `items` 中必须包含议价 SKU，且数量一致
- 其他非议价 SKU 可以一起下单（按原价）


## 查询议价状态
### 工具
`negotiation_status(conversation_id=xxx)`

### 返回信息
- `base_price_yuan`：原价
- `last_counter_yuan`：最后一次出价
- `agreed_price_yuan`：成交价（如果有）
- `business_status`：open / accepted / rejected / expired
- `expires_at`：过期时间

### 使用场景
- 用户："我之前议价的那个怎么样了？"
- 用户："议价过期了吗？"


## 错误处理
| 错误 | 原因 | 解决方案 |
|------|------|---------|
| `sku_negotiation_disabled` | 商品不支持议价 | 按原价购买 |
| `offer_below_floor` | 出价过低 | 提高出价 |
| `negotiation_not_accepted` | 议价未达成 | 继续议价或放弃 |
| `negotiation_expired` | 议价已过期 | 重新议价 |
| `negotiation_already_used` | 议价已消费 | 重新议价 |
| `negotiation_quantity_mismatch` | 下单数量不一致 | 调整 quantity |


## 议价策略建议
### 1. 首次出价
- 建议出原价的 70%-80%
- 太低会被拒绝，太高没有议价空间

### 2. 还价策略
- 卖家还价后，可以出（卖家价 + 自己价）/ 2
- 逐步逼近，通常 2-3 轮能成交

### 3. 最终报价
- 卖家给出 `final_offer` 后，通常不能再议价
- 要么接受，要么放弃

### 4. 过期时间
- 议价会话通常有 15-30 分钟有效期
- 过期后需要重新议价
- 建议尽快决策