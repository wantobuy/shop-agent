from pathlib import Path

from shop_agent import SkillRegistry

REAL_SKILLS = Path(__file__).resolve().parents[1] / "src/shop_agent/packs/ecommerce/skills"


def _write(root: Path, name: str, triggers: list[str], tools: list[str], body: str) -> None:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "description: 测试技能\n"
        f"triggers: [{', '.join(triggers)}]\n"
        "tools:\n" + "".join(f"  - {t}\n" for t in tools) + "---\n" + body,
        encoding="utf-8",
    )


def test_load_and_select(tmp_path):
    _write(tmp_path, "search_skill", ["搜", "找"], ["product_search"], "# 搜索")
    _write(tmp_path, "cart_skill", ["购物车"], ["cart_add"], "# 购物车")
    reg = SkillRegistry.load([tmp_path])
    assert len(reg) == 2
    assert reg.select("帮我找个显示器").name == "search_skill"
    assert reg.select("看看购物车").name == "cart_skill"
    assert reg.select("随便聊聊") is None


def test_multi_dir_override(tmp_path):
    d1, d2 = tmp_path / "one", tmp_path / "two"
    _write(d1, "search_skill", ["搜"], ["product_search"], "# v1")
    _write(d2, "search_skill", ["搜"], ["product_search"], "# v2")
    reg = SkillRegistry.load([d1, d2])
    assert "v2" in reg.get("search_skill").body


def test_missing_tool_warns_but_loads(tmp_path):
    _write(tmp_path, "search_skill", ["搜"], ["not_exist_tool"], "# x")
    reg = SkillRegistry.load([tmp_path], available_tools={"product_search"})
    assert reg.select("搜一下") is not None


def test_empty_dirs_is_silent():
    assert len(SkillRegistry.load([])) == 0


def test_guide_skill_preferred_over_search():
    reg = SkillRegistry.load(REAL_SKILLS)

    assert reg.select("去 阿尔山 有什么旅行攻略吗，给我找找").name == "guide_skill"
    assert reg.select("帮我找旅行箱").name == "search_skill"
