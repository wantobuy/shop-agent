---
name: refund_skill
description: 退款、退货
triggers: [退款, 退货]
tools:
  - refund
  - refund_status
  - ship_return
---



## 退款

### 工具
`refund(agent_user_ref, order_id, items, type, reason)`

### 退款类型
1. **仅退款**（type="refund"）
   - 适用于 PAID 状态（未发货）
   - 立即发起退款

2. **退货退款**（type="return_refund"）
   - 适用于 DELIVERED / COMPLETED 状态（已发货）
   - 需要买家先寄回商品
   - 卖家签收验收后才退款

### 核心约束
1. **只有 PAID / DELIVERED / COMPLETED / PARTIALLY_REFUNDED 状态可以退款**
2. **未发货订单只能申请仅退款**
3. **已发货订单必须退货退款**
4. **部分退款需要传 items**
   - `items=[{"order_item_id": xxx, "quantity": 1}]`
   - 不传 items 表示全额退款

### 退款流程
用户："我要退款"
→ 检查订单状态
→ 如果 PAID：
→ refund(order_id=xxx, type="refund")
→ 返回退款单信息
→ 如果 DELIVERED / COMPLETED：
→ refund(order_id=xxx, type="return_refund")
→ 返回退款单信息
→ 提示用户："请寄回商品，然后调用 ship_return 填写退货单号"


## 填写退货物流

### 工具
`ship_return(agent_user_ref, refund_id, logistics_no)`

### 核心约束
1. **只有退货退款类型的退款单可以填写物流**
2. **只有 PENDING_SHIP / SHIPPED 状态可以填写**
3. **已验收或已终结的退款单不能再改**

### 流程
用户："我寄回去了，单号是 SF123456"
→ ship_return(refund_id=xxx, logistics_no="SF123456")
→ 返回退货状态
→ 向用户展示："退货物流已登记，等待卖家签收"


## 查询退款进度

### 工具
`refund_status(agent_user_ref, refund_id)`

### 返回信息
- `status`：退款状态（pending / success / failed / closed）
- `return_status`：退货状态（pending_ship / shipped / received / inspected）
- `return_logistics_no`：退货物流单号
- `failed_reason`：失败原因

### 使用场景
- 用户："退款进度怎么样了？"
- 用户："卖家签收了吗？"

## 错误处理

| 错误 | 原因 | 解决方案 |
|------|------|---------|
| `order_already_paid` | 订单已支付 | 无需重复支付 |
| `order_not_payable` | 订单状态不允许支付 | 检查订单状态 |
| `order_not_refundable` | 订单状态不允许退款 | 检查订单状态 |
| `refund_exceeds_payable` | 退款金额超过应付金额 | 检查退款金额 |
| `refund_not_pending` | 退款单已终结 | 无法修改 |


## 支付与订单状态的衔接
- 支付完成后：
1. 订单状态自动从 PENDING_PAYMENT 转为 PAID
2. 向用户展示："支付成功，订单已确认"
3. 等待卖家发货

- 退款完成后：
1. 订单状态自动从 REFUNDING 转为 REFUNDED / PARTIALLY_REFUNDED
2. 向用户展示："退款成功，金额 ¥XX.XX 已退回您的账户"