---
name: cart_skill
description: 管理购物车，包括加购、查看、修改数量、清空、跨店购物车汇总
triggers: [加购, 购物车, 加入购物车, 买这个, 清空, 修改数量, 删除, 移除]
tools:
  - cart_add
  - cart_view
  - cart_update
  - cart_clear
---

## 核心模型

后端只有一套购物车工具，**没有 seller_slug 参数**——店铺由工具从 `sku_id` 自动反查。
跨店加购和单店加购用的是同一个 `cart_add`，你只需传 sku_id 和数量。

## 上下文变量（权威来源）

- **`user_product_refs`**：用户在前端显式选中的商品（宿主注入）。形如
  `[{"sku_id": 23274, "title": "..."}, ...]`。用户说「买这个/第一个」时优先取这里。
- **`recent_products`**：本轮工具返回值自动沉淀的最近商品列表（含真实 sku_id）。
  `user_product_refs` 为空时从这里挑用户指定的那件。
- 两者都在 system prompt 的【本轮上下文】块里，直接读值，禁止从对话历史猜 sku_id。

## 加购商品

### 工具
`cart_add(sku_id, quantity, idempotency_key?)`

### 核心约束
1. **必须用 sku_id，不是 product_id**
   - sku_id 是具体规格（如"白色 S码"），product_id 是 SPU
   - 用错会报 `sku_not_found`
2. **同一 sku 多次 cart_add 会累加数量**
   - 用户说"再加 2 个" → `cart_update(sku_id, quantity=当前数量+2)`
   - 不确定当前数量 → 先 `cart_view` 查看
3. **sku_id 必须从【本轮上下文】的 user_product_refs / recent_products 中提取真实值，不要猜测**
4. **quantity 范围 1-999**

### 加购流程
用户："买第一个"
→ 从 user_product_refs（无则 recent_products）提取 sku_id
→ `cart_add(sku_id=23274, quantity=1)`
→ 正文只确认一句"已加入购物车"；件数、金额、明细由购物车卡片展示，不要复述

## 查看购物车

### 工具
`cart_view()`

- 返回该用户跨店汇总（`carts` 列表 + `grand_total_yuan`）
- 无需任何店铺参数

### 展示格式
购物车内容由**购物车卡片**自动展示，正文不要罗列商品/店铺/金额，也不要写
「您的购物车：」「总计：N 个店铺，M 件商品，¥XX」。只回一句简短结论或下一步动作。

## 修改数量

### 工具
`cart_update(sku_id, quantity)`

- 店铺由 sku_id 反查，无需传店铺参数
- `quantity=0` 等价于删除该商品
- 商品不在购物车报 `cart_item_not_found`，先 `cart_view` 确认
- 库存不足报 `insufficient_stock`，提示减少数量或换商品

## 清空购物车

### 工具
`cart_clear()`

- GLOBAL 作用域：一次清空该用户在所有店铺的购物车
- 清空前必须向用户确认："确定要清空购物车吗？"
- 清空后反馈："已清空购物车"

## 错误处理
| 错误 | 原因 | 解决方案 |
|------|------|---------|
| `sku_not_found` | 用了 product_id 或 SKU 不存在 | 用 `product_search` 重新搜索，提取正确的 sku_id |
| `resource_not_found` | SKU 不属于当前店铺作用域（店铺 agent）或无权访问 | 从搜索结果重新选商品 |
| `cart_item_not_found` | SKU 不在购物车 | 先 `cart_view` 查看购物车内容 |
| `insufficient_stock` | 库存不足 | 减少 quantity 或换其他商品 |

## 与下单的衔接
加购完成后用户说"下单"或"结算"：
1. 直接调 `checkout`；不传 items 即从购物车读取
2. GLOBAL 作用域跨店拆单，店铺作用域只结算当前店（由连接 Host 决定，不由参数决定）
3. 两者都返回 `batch_id`，后续用 `pay(batch_id)` 支付
