---
name: payment_skill
description: 支付订单、查询支付状态
triggers: [支付, 付款, 付钱, 买单, 确认支付]
tools:
  - pay
  - payment_status
---

## 核心模型

后端只有一套工具，**没有 seller_slug 参数**：支付按批次操作，与店铺无关。
作用域由连接 Host 决定，不由参数决定。

**单店与跨店下单都产出支付批次，`pay` / `payment_status` 永远只收 `batch_id`，不收 `order_id`。**

> **身份参数**：所有工具的 `agent_user_ref` 都由服务端按当前登录身份注入，
> 调用时可省略；即使填写也会被覆盖，不要编造。

## 支付订单

### 工具
`pay(batch_id, agent_user_ref?)`

### 核心约束
1. **必须先向用户确认支付**
   - 订单详情由订单卡片展示，正文只做简短确认
   - 询问："确认支付吗？"
   - 用户确认后才能调用
2. **batch_id 来自 checkout 的返回值**
   - 不要自己拼批次号，不要传 order_id 或 order_no
3. **同一批次重复调用会复用已有支付单**
   - 不会重复扣款，但链接可能过期，需要重新生成
4. **返回的是网页收银台链接**
   - `pay_url` 是支付宝收银台 URL，不是支付码，不要自行编码成二维码
   - 若返回 `qr_code` 字段才可直接展示图片

### 支付流程
用户："支付"
→ 检查 user_confirmed_payment
→ 为 False 时展示确认卡并询问
→ 用户确认后设置 user_confirmed_payment=True
→ `pay(batch_id=xxx)`
→ 向用户展示支付链接，并提示付款后点「我已支付」

## 查询支付状态

### 工具
`payment_status(batch_id, agent_user_ref?)`

### 返回信息
- `paid=True`：支付成功，所有子订单自动转为 PAID
- `paid=False`：未支付或支付处理中

### 使用场景
- 用户："我支付了吗？" / "支付成功了吗？"
- 前端「我已支付」按钮触发的状态同步
