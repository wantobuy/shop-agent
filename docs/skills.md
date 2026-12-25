# Skill

Skill 是“场景级执行规范”：命中后告诉模型该用什么工具、按什么顺序、输出什么格式。

## 目录结构

```text
skills/
└── guide/
    └── SKILL.md
```

## SKILL.md

```markdown
---
name: guide_skill
description: 旅行攻略、景点、注意事项
triggers: [攻略, 指南, 游记, 旅行攻略, 景点]
tools: [guide_search]
---
# 旅行攻略

- 只使用 guide_search，不要用 product_search 搜攻略
- query 带目的地、时间、场景
- 空结果最多换 2 次词，仍为空就说明没找到
```

字段：

| 字段 | 作用 |
|---|---|
| `name` | 技能名，出现在日志和路由结果里 |
| `description` | 给路由/模型看的简介 |
| `triggers` | 命中词，支持中英文 |
| `tools` | 命中后工具收窄范围；不写表示全量 |

## 加载技能

```python
agent = ShopAgent(
    llm={...},
    tools=tools,
    skills_dirs=["skills"],
    strict_skills=False,  # 未命中时回退全量工具
)
```

电商内置技能在 `src/shop_agent/packs/ecommerce/skills/`，可以直接作为模板复制。

## 设计建议

- 一个 Skill 只解决一类场景；
- `tools` 只放这个场景真正需要的工具；
- 正文写“禁止做什么”比写“尽量做什么”更有效；
- 工具名变化时同步改 `tools`，否则会被收窄成空集。

## 对应示例

`examples/04_skills.py` + `examples/skills/guide/SKILL.md`：命中后 `session.started.skill`
会带出技能名，可以直接看到工具收窄的效果。
