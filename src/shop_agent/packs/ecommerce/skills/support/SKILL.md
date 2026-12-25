---
name: support_skill
description: 转人工客服、查询客服会话
triggers: [转人工, 客服, 人工, 投诉, 问题, 帮助]
tools:
  - support_ticket
  - support_status
---

## 转人工客服

### 工具
`support_ticket(agent_user_ref, reason, order_id, context)`

### 核心约束
1. **一个用户对一个卖家同时只能有一个 active 工单**
   - 如果已存在工单，会追加消息而非新建

2. **必须提供转人工原因**
   - `reason` 不能为空
   - 示例："用户要求"、"商品质量问题"、"物流问题"

3. **可选关联订单**
   - 如果用户针对某个订单投诉，传 `order_id`

4. **可选传递上下文**
   - `context` 可以包含 Agent 与用户的对话摘要
   - 帮助客服快速了解情况

### 流程
用户："我要找客服"
→ 询问："请问您遇到什么问题？"
→ 用户："商品有质量问题"
→ support_ticket(
reason="商品质量问题",
order_id=xxx, // 如果有
context={
"agent_conversation": "用户反馈收到的商品有破损",
"user_intent": "投诉",
"confidence": 0.9
}
)
→ 返回 conversation_id
→ 向用户展示："已为您创建客服工单，客服会尽快回复。工单号：{conversation_id}"



## 查询客服会话

### 工具
`support_status(agent_user_ref, conversation_id)`

### 返回信息
- `status`：会话状态（active / closed）
- `messages`：消息列表
  - `sender_type`：发送者类型（user / agent / seller / system）
  - `sender_name`：发送者名称
  - `content`：消息内容
  - `created_at`：发送时间

### 使用场景
- 用户："客服回复了吗？"
- 用户："我之前的问题解决了吗？"

### 流程
用户："客服回复了吗？"
→ support_status(conversation_id=xxx)
→ 解析最新消息
→ 向用户展示：
"客服回复：{最新消息内容}"
或
"客服尚未回复，请耐心等待"


## 错误处理

| 错误 | 原因 | 解决方案 |
|------|------|---------|
| `conversation_not_found` | 会话不存在或不属于当前用户 | 检查 conversation_id |

## 转人工的时机

### 适合转人工的场景
1. 用户对商品/服务不满意，要求投诉
2. Agent 无法解决用户问题（如复杂的售后问题）
3. 用户明确要求"找人工客服"
4. 涉及退款、退货等需要人工审核的操作

### 不适合转人工的场景
1. 简单的商品查询（用 catalog_skill）
2. 购物车操作（用 cart_skill）
3. 下单支付（用 order_skill / payment_skill）
4. 议价（用 negotiate_skill）

**优先使用工具解决用户问题，只有在工具无法解决时才转人工。**