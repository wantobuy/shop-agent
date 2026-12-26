"""examples 一键冒烟测试：逐个离线跑每个示例，验证主链路没崩。

设计原则：
- 全部强制离线模式（清空 SHOP_LLM_API_KEY / SHOP_MCP_URL / SHOP_MCP_KEY），
  不依赖任何外部 Key，保证在干净机器上也能跑；
- 每个示例以子进程方式运行，超时即判失败，单个挂掉不影响其余；
- 只要求「进程退出码为 0 且没有 Traceback」，不校验业务输出内容——
  业务断言交给其余单测，这里只管示例能不能起来、能不能跑完。

跳过的示例（不适合无头冒烟）：
- 03_fastapi_server：起 HTTP 服务常驻，需人工访问；
- 07_custom_mcp_server / mock_mcp_server：需两个终端的 server 模式；
- 10_buyer_auth：依赖业务后端的买家认证 HTTP 接口（A2A_BASE_URL）。

两种跑法：
    pytest tests/test_examples_smoke.py                      # 被 pytest 自动发现
    PYTHONPATH=./src python tests/test_examples_smoke.py     # 手动一键跑，带汇总
    PYTHONPATH=./src python tests/test_examples_smoke.py 11 12   # 只跑指定编号
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = REPO_ROOT / "examples"


@dataclass
class Case:
    num: str
    script: str
    args: list[str] = field(default_factory=list)
    timeout: int = 60
    note: str = ""


# 不传额外参数的就用脚本自己的默认提问，保证覆盖「找抽纸 / 选购 / 加购」主链路
CASES: list[Case] = [
    Case("00", "00_official_mcp.py", args=["--list"], note="裸 MCP：只列工具快照，不发起调用"),
    Case("01", "01_lite_chat.py", note="最小 Agent + 本地商品搜索"),
    Case("02", "02_ecommerce_cards.py", note="MCP 工具 + 商品卡片"),
    Case("04", "04_skills.py", note="SKILL.md 命中选购攻略"),
    Case("05", "05_middleware.py", note="审计 / 限流 / 拦截支付"),
    Case("06", "06_storage.py", timeout=90, note="会话持久化（默认只探测 memory/file）"),
    Case("08", "08_custom_pack.py", note="自定义 Pack + 卡片"),
    Case("09", "09_full_shopping.py", timeout=90, note="完整购物链路（路由+技能+中间件+闸门）"),
    Case("11", "11_langchain_integration.py", timeout=90, note="ShopAgent 包成 LangChain 工具"),
    Case("12", "12_langgraph_integration.py", timeout=90, note="ShopAgent 包成 LangGraph 自定义 node"),
]

SKIPPED: list[tuple[str, str]] = [
    ("03", "起 HTTP 服务常驻，需人工访问页面（用 03 自己跑）"),
    ("07", "需两个终端的 server 模式（--serve + 接回）"),
    ("10", "依赖业务后端买家认证接口（A2A_BASE_URL）"),
]

# 强制离线：把可能存在的真实 Key / MCP 配置全部清空
OFFLINE_ENV = {
    "SHOP_LLM_API_KEY": "",
    "SHOP_MCP_URL": "",
    "SHOP_MCP_KEY": "",
    "A2A_BASE_URL": "",
}


def run_case(case: Case) -> tuple[bool, str]:
    """跑单个示例，返回 (是否成功, 失败/摘要文本)。"""
    env = os.environ.copy()
    env.update(OFFLINE_ENV)
    env["PYTHONPATH"] = f"{REPO_ROOT / 'src'}{os.pathsep}{EXAMPLES_DIR}"

    cmd = [sys.executable, str(EXAMPLES_DIR / case.script), *case.args]
    try:
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=case.timeout,
            cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        return False, f"超时（>{case.timeout}s）"

    out = (proc.stdout or "") + (proc.stderr or "")

    if proc.returncode != 0:
        tail = "\n".join(out.strip().splitlines()[-6:])
        return False, f"退出码={proc.returncode}\n{tail}"

    if "Traceback" in out:
        tail = "\n".join(out.strip().splitlines()[-6:])
        return False, f"出现 Traceback（退出码却是 0）\n{tail}"

    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    return True, (lines[-1][:100] if lines else "(无输出)")


# ---------------------------------------------------------------------------
# pytest 入口：每个示例一个用例，自动发现、可单跑
# ---------------------------------------------------------------------------
import pytest  # noqa: E402


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.num}-{c.script}")
def test_example_runs_offline(case: Case):
    ok, msg = run_case(case)
    assert ok, f"示例 {case.num} {case.script} 跑挂了：\n{msg}"


# ---------------------------------------------------------------------------
# 手动一键跑入口：python tests/test_examples_smoke.py [编号...]
# ---------------------------------------------------------------------------
def main(argv: list[str]) -> int:
    selected = [c for c in CASES if (not argv or c.num in argv)]
    if not selected:
        print(f"没有匹配的示例。可选编号：{', '.join(c.num for c in CASES)}")
        return 2

    print(f"=== examples 冒烟测试（离线模式，{sys.executable}）===\n")
    failed: list[tuple[str, str]] = []

    for case in selected:
        t0 = time.monotonic()
        ok, msg = run_case(case)
        elapsed = time.monotonic() - t0
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {case.num} {case.script}  ({elapsed:.1f}s)")
        if case.note:
            print(f"       · {case.note}")
        for ln in msg.splitlines():
            print(f"       {ln}")
        print()
        if not ok:
            failed.append((case.num, msg))

    print("=" * 50)
    print(f"通过 {len(selected) - len(failed)} / {len(selected)}")
    if failed:
        print("失败：")
        for num, msg in failed:
            print(f"  ✗ {num}: {msg.splitlines()[0]}")

    skipped_nums = [s for s, _ in SKIPPED if (not argv or s in argv)]
    if skipped_nums:
        print(f"\n已跳过（不适合无头冒烟）：{', '.join(skipped_nums)}")
        for s, reason in SKIPPED:
            if s in skipped_nums:
                print(f"  - {s}: {reason}")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
