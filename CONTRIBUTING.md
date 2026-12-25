# 参与贡献

感谢你愿意改进 shop-agent。下面是本地开发和提交的基本流程。

## 环境准备

```bash
git clone https://github.com/wantobuy/shop-agent
cd shop-agent
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all,dev]"
```

需要 Python 3.11+。不想配置模型 Key 时，示例和测试都可以用内置的脚本化模型
（`shop_agent.testing.scripted`），不需要调用真实模型。

## 跑测试

```bash
pytest -q                 # 全量
pytest tests/test_loop.py -q
ruff check src tests examples
```

提交前请保证 `pytest` 与 `ruff` 都是绿的；CI 会在 3.11 / 3.12 / 3.13 上各跑一遍。

## 改代码的边界

| 想改什么 | 推荐做法 |
|---|---|
| 模型 / MCP / 存储 / 范式 | 改配置，不改内核 |
| 重试、限流、审计、脱敏 | 写 Middleware |
| 行业能力（卡片、渲染、钩子） | 写 Pack |
| 推理策略（并行、多 agent） | 写 Paradigm |
| 事件协议语义 | 不建议改，会破坏前端兼容 |

新增能力优先做成上面的扩展点实现，而不是往 `core/` 里加分支。

## 加示例

示例放在 `examples/`，命名 `NN_名称.py`，要求：

- 顶部 docstring 写清用途和运行命令；
- 默认零配置可跑（脚本化模型或本地假工具），需要真实 Key 时在 `_env.py` 里取；
- 只用公开 API，不 import `tests/` 里的东西。

## 文档

文档是 Markdown，位于 `docs/`，用 mkdocs-material 构建：

```bash
mkdocs serve     # 本地预览 http://127.0.0.1:8000
mkdocs build     # 产物在 site/
```

改完代码如果影响用法，请同步更新对应文档页，并在 `CHANGELOG.md` 的 `Unreleased` 下补一行。

## 提交

- 一个 PR 做一件事，附上复现步骤或截图；
- commit message 用祈使句，说明「做了什么」而不是「改了哪些文件」；
- 涉及行为变更的，请补测试。

安全问题请不要开公开 issue，处理方式见 `SECURITY.md`（如已配置）或直接联系维护者。
