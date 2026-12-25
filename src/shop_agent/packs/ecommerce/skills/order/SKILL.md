---
name: order_skill
description: 创建订单、查询订单、修改订单、取消订单
triggers: [下单, 结算, 订单, 查订单, 修改订单, 取消订单, 收货地址, 确认收货]
tools:
  - checkout
  - order_view
  - orders
  - order_update
  - order_status
---

## 核心模型

后端只有一套工具，**没有 seller_slug 参数**：店铺由资源 ID 自动反查（订单/退款/会话自带 seller_id）。
作用域由连接 Host 决定，不由参数决定。
**单店与跨店下单都产出 PaymentBatch，`checkout` 返回 `batch_id`，支付统一用 `pay(batch_id)`。**

## 创建订单

### 工具
`checkout(receiver_snapshot, items?, negotiation_thread_id?, idempotency_key?)`

### 下单模式
1. **从购物车下单**（items 不传）：按当前作用域读取购物车，下单后清空对应购物车
2. **直接商品下单**（items 传入）：跳过购物车，格式 `items=[{"sku_id": 123, "quantity": 2}]`
   - 仅店铺作用域支持；全局作用域传 items 会报 `global_scope_items_unsupported`

### 收货地址提取
用户提供"姓名 + 电话 + 地址"时，立即构造 `receiver_snapshot`：
```python
{"name": "张三", "phone": "13800138000", "province": "广东省",
 "city": "深圳市", "district": "南山区", "detail": "科技园路 1 号"}
```
若界面已给出地址确认卡，以卡片中的结构化地址为最高优先级，不要再猜。

### 核心约束
1. 必须先向用户确认收货信息，确认后再调用
2. 购物车为空时不能从购物车下单（报 `cart_empty`）
3. 议价下单必须传 `negotiation_thread_id`，且 items 中含议价 SKU、数量一致

### 订单状态枚举
1 待支付 / 2 已支付 / 3 已发货 / 4 已完成 / 5 已取消 / 6 退款中 / 7 已退款 / 8 部分退款

## 查询订单

### 工具
- `orders(status?, page?, page_size?)`
  - 全局作用域：按支付批次聚合，返回 `batches`
  - 店铺作用域：返回 `orders`
- `order_view(order_id? 或 order_no?)`

### 查询场景
- "待支付订单" → `orders(status=1)`
- "历史订单" → `orders(status=4)` 或不传 status
- "这个订单详情" → `order_view(order_id=xxx)`

### 注意事项
- order_id 是数字 ID，order_no 是字符串单号，两者至少传一个
- **查询结果由订单卡片展示**：正文不要输出订单号/金额表格，也不要写「您目前有 N 个待支付批次」这类统计开头；只说一句结论或下一步动作
- 指代订单用「第 N 笔」，与前端卡片角标一致

## 修改订单

### 工具
`order_update(order_id, receiver_snapshot?, items?)`

### 核心约束
1. 只有 PENDING_PAYMENT 状态允许修改
2. 修改商品会作废旧支付链接，需要重新 `pay(batch_id=...)`
3. 库存不足会整体回滚
4. 传 receiver_snapshot 整体替换收货信息；传 items 全量替换商品列表

## 取消 / 确认收货 / 申请退款

### 工具
`order_status(order_id, action, reason?)`

- `action="cancel"`：仅 PENDING_PAYMENT，取消后回补库存
- `action="confirm_received"`：仅 DELIVERED，变为 COMPLETED
- `action="request_refund"`：PAID / DELIVERED，变为 REFUNDING，需卖家审核

### 错误处理
| 错误 | 原因 | 解决方案 |
|------|------|---------|
| `cart_empty` | 购物车为空 | 先加购 |
| `order_not_found` | 订单不存在或不属于当前用户 | 检查 order_id |
| `order_not_modifiable` | 状态不允许修改 | 只有 PENDING_PAYMENT 可修改 |
| `insufficient_stock` | 库存不足 | 减少数量或换商品 |
| `negotiation_not_accepted` | 议价未达成 | 继续议价或放弃 |
| `negotiation_quantity_mismatch` | 议价数量不一致 | 调整 quantity 与议价时一致 |

## 订单与支付的衔接
下单完成后：
1. 订单详情由订单卡片展示，正文只做简短确认
2. 询问："确认支付吗？"
3. 用户确认后用 `checkout` 返回的 `batch_id` 调 `pay(batch_id=xxx)`
不要在下单后立即调用支付工具，必须先向用户确认。
