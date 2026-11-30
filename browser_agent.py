# -*- coding: utf-8 -*-
"""阶段 4 产出之三：browser agent —— 用真浏览器完成多步网页任务。

架构：AgentScope Agent（ReAct 循环）+ Playwright 无头浏览器。
浏览器被包装成 4 个工具交给模型，模型自己决定「去哪、点哪、填什么」：

- navigate(url)                 跳转网页，返回页面摘要 + 可交互元素清单
- click(index)                  点击清单里编号为 index 的元素
- fill(index, text, submit)     在输入框里填字，可选回车提交
- read_page()                   重新读取当前页面

安全措施：
- 无头模式，不弹窗；
- max_iters=20，防止无限循环烧钱；
- 所有工具标记只读并预放行（本 demo 只逛公开网页；生产环境必须收紧）。

运行：
    powershell -ExecutionPolicy Bypass -File .\run_browser.ps1
    # 或带任务：
    .\run_browser.ps1 "用浏览器打开 https://www.python.org 找到 Downloads 页，确认最新稳定版版本号"
"""
import asyncio
import os
import re
import sys

from agentscope.agent import Agent, ReActConfig
from agentscope.credential import DeepSeekCredential
from agentscope.event import EventType
from agentscope.message import Msg, TextBlock
from agentscope.model import DeepSeekChatModel
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit
from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
ALLOW = PermissionDecision(
    behavior=PermissionBehavior.ALLOW,
    message="浏览器只读操作（导航/点击/读取），允许自动执行。",
)

# 给页面上的可交互元素编号并标记 data-bidx，保证"清单里的编号"
# 和实际点击的元素一一对应（只统计可见元素）
JS_INDEX_ELEMENTS = """() => {
  const out = [];
  for (const el of document.querySelectorAll('a,button,input,select,textarea')) {
    if (!el.offsetParent) continue;
    const text = (el.innerText || el.value || el.placeholder
                  || el.getAttribute('aria-label') || '').trim()
                 .replace(/\\s+/g, ' ').slice(0, 50);
    const tag = el.tagName.toLowerCase();
    if (!text && tag !== 'input') continue;
    const idx = out.length;
    el.setAttribute('data-bidx', String(idx));
    out.push({
      i: idx,
      tag: tag,
      text: text || ('input type=' + (el.type || 'text')),
      href: tag === 'a' ? (el.getAttribute('href') || '') : '',
    });
  }
  return out;
}"""


async def make_browser_tools(pw):
    """启动无头浏览器，返回 (tools, browser)。工具用闭包共享同一个 page。"""
    browser = await pw.chromium.launch(headless=True)
    page = await browser.new_page(
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
        ),
    )

    async def _snapshot() -> str:
        """当前页面状态：标题 + 正文摘要 + 可交互元素清单。"""
        title = await page.title()
        url = page.url
        body = await page.inner_text("body")
        body = re.sub(r"\s+", " ", body).strip()[:1200]
        elements = await page.evaluate(JS_INDEX_ELEMENTS)
        lines = [f"当前页面：{title}", f"地址：{url}", "", "正文摘要：", body, ""]
        if elements:
            lines.append("可交互元素（用编号操作它们）：")
            for e in elements[:50]:
                suffix = f"  链接:{e['href']}" if e["href"] else ""
                lines.append(f"[{e['i']}] <{e['tag']}> {e['text']}{suffix}")
        else:
            lines.append("（本页没有检测到可交互元素）")
        return "\n".join(lines)

    async def navigate(url: str) -> str:
        """Navigate the browser to a URL and return the page snapshot.

        Args:
            url: Full URL starting with http:// or https://.
        """
        if not url.startswith(("http://", "https://")):
            return "错误：url 必须以 http:// 或 https:// 开头。"
        try:
            await page.goto(url, timeout=30000, wait_until="domcontentloaded")
        except Exception as e:  # noqa: BLE001
            return f"导航失败：{type(e).__name__}: {e}"
        return await _snapshot()

    async def click(index: int) -> str:
        """Click an interactive element by its index from the snapshot.

        Args:
            index: The [index] number shown in the element list.
        """
        try:
            await page.locator(f'[data-bidx="{index}"]').click(timeout=10000)
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception as e:  # noqa: BLE001
            return f"点击失败：{type(e).__name__}: {e}"
        return await _snapshot()

    async def fill(index: int, text: str, submit: bool = False) -> str:
        """Type text into an input element, optionally pressing Enter.

        Args:
            index: The [index] number of the input from the snapshot.
            text: Text to type into the field.
            submit: True to press Enter after typing (e.g. submit a search).
        """
        try:
            loc = page.locator(f'[data-bidx="{index}"]')
            await loc.fill(text, timeout=10000)
            if submit:
                await loc.press("Enter")
                await page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception as e:  # noqa: BLE001
            return f"填写失败：{type(e).__name__}: {e}"
        return await _snapshot()

    async def read_page() -> str:
        """Re-read the current page snapshot (title, text, elements)."""
        return await _snapshot()

    tools = [
        FunctionTool(navigate, is_read_only=True, permission=ALLOW),
        FunctionTool(click, is_read_only=True, permission=ALLOW),
        FunctionTool(fill, is_read_only=True, permission=ALLOW),
        FunctionTool(read_page, is_read_only=True, permission=ALLOW),
    ]
    return tools, browser


SYSTEM_PROMPT_BROWSER = """你是一个浏览器操作员。你面前有一台无头浏览器，用 4 个工具操作它：

- navigate：去某个网址
- click：点击元素清单里编号 [n] 的元素
- fill：往输入框 [n] 填字，submit=True 表示回车提交
- read_page：重新看一眼当前页面

每次操作后你都会收到新的页面快照（标题、正文摘要、带编号的元素清单）。
工作方式：
1. 先规划要点的链接/要填的框，再动手，不要乱点；
2. 找到目标信息后立刻停止操作，整理答案；
3. 页面打不开或连续两次操作无进展，就换路线或如实报告失败；
4. 回答时说明信息来自哪个页面（给出最终停留的网址）。"""


async def main() -> None:
    """Run one browser task end-to-end."""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise RuntimeError("请先设置 DEEPSEEK_API_KEY（或使用 run_browser.ps1）。")

    task = sys.argv[1] if len(sys.argv) > 1 else (
        "用浏览器打开 https://www.python.org，进入 Downloads（下载）页面，"
        "确认目前最新的稳定版本号是多少。"
    )

    async with async_playwright() as pw:
        print("[准备] 正在启动无头浏览器...")
        tools, browser = await make_browser_tools(pw)

        toolkit = Toolkit(tools=tools)
        agent = Agent(
            name="浏览器操作员",
            system_prompt=SYSTEM_PROMPT_BROWSER,
            model=DeepSeekChatModel(
                credential=DeepSeekCredential(
                    api_key=api_key,
                    base_url="https://api.deepseek.com",
                ),
                model="deepseek-chat",
                stream=True,
            ),
            toolkit=toolkit,
            # 长程任务保险丝：最多 20 轮"思考-行动"，防止无限点击
            react_config=ReActConfig(max_iters=20),
        )

        print(f"\n[任务] {task}\n")
        msg = Msg(name="用户", role="user", content=[TextBlock(text=task)])
        print("[浏览器操作员] ", end="")
        try:
            async for evt in agent.reply_stream(msg):
                if evt.type == EventType.TOOL_CALL_START:
                    print(f"\n  -> 调用工具：{evt.tool_call_name}", end="")
                elif evt.type == EventType.TOOL_RESULT_START:
                    print(f"   ({evt.tool_call_name} 完成)\n[浏览器操作员] ", end="")
                elif evt.type == EventType.TEXT_BLOCK_DELTA:
                    print(evt.delta, end="")
        finally:
            print("\n")
            await browser.close()
            print("[退出] 浏览器已关闭")


if __name__ == "__main__":
    asyncio.run(main())
