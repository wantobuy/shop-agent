---
name: search_skill
description: 搜索商品、跨店比价、查看商品详情
triggers: [搜, 找, 查商品, 有什么, 推荐, 多少钱, 比价, 看看]
tools:
  - product_search
  - product_lookup
  - product_detail
---

# 搜索商品

## 强制规则
**必须先调用 `product_search` 获取真实商品数据，禁止凭记忆/训练数据编造商品名称、价格、SKU ID。**
你不认识任何具体商品——所有商品信息只能来自工具返回值。

## 工具选择
- **跨店找（默认）**：`product_search(query, filters)`
- **限定某店找**：`product_search(query, filters)` 且 `filters.seller_id = 店铺ID`（不是 seller_slug 参数）
- **看详情**：`product_lookup(sku_ids=[...])` 或 `product_detail(product_id=...)`

工具没有 seller_slug 参数，店铺用 `filters.seller_id` 传入。

## 商品展示格式（强制）
每项必须包含 5 要素，**SKU ID 绝对不能省略**：
1. 参半牙膏... (¥13.59) [nike2] - SKU: 23274


## 分页（重要）
- 默认传 `pagination={"page": 1, "page_size": 12}`；
  不要用 10，PC 端 3 列布局下 12 条才能填满最后一行。
- 只有用户明确要求更多时才调整。

## 搜索约束
- 不要用搜索工具搜"购物车/订单/物流"这类非商品词
- 每轮对话最多 3 次 search，超过后从已有结果中选
- 用户带量词（大包/整箱/30卷）时，把量词加进 query
- 结果不匹配时换词重搜，但不要连续用相同 query

## 价格过滤
`filters.price_min/price_max` 单位是**元**，必须传**字符串**：
- 30 元 → `"30.00"`
- 预算 100 元 → `filters.price_max="100.00"`
- 必须传字符串，不要传数字，也不要自行换算（直接写用户说的元数）。