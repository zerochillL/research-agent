# -*- coding: utf-8 -*-
"""一个能自主搜索、自主计算的小智能体。

运行前设置环境变量 DEEPSEEK_API_KEY，然后：
    python mini_agent.py
"""
import asyncio
import html as H
import math
import os
import re
import urllib.parse
import urllib.request

from agentscope.agent import Agent
from agentscope.credential import DeepSeekCredential
from agentscope.event import EventType
from agentscope.message import Msg, TextBlock
from agentscope.model import DeepSeekChatModel
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit
from datetime import datetime

# 伪装成普通浏览器，避免搜索站点直接拒绝请求
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}


def web_search(query: str, top_k: int = 5) -> str:
    """Search the web and return the top results.

    Args:
        query: Keywords to search for.
        top_k: How many results to return, at most 10.
    """
    url = (
        "https://cn.bing.com/search?q="
        + urllib.parse.quote(query)
        + "&setlang=zh-CN"
    )
    page = urllib.request.urlopen(
        urllib.request.Request(url, headers=HEADERS),
        timeout=20,
    ).read().decode("utf-8", "ignore")

    blocks = re.findall(r'<li class="b_algo".*?</li>', page, re.S)
    lines = []
    for block in blocks[:top_k]:
        m = re.search(
            r'<h2.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            block,
            re.S,
        )
        if not m:
            continue
        link = H.unescape(m.group(1))
        title = H.unescape(re.sub("<.*?>", "", m.group(2))).strip()
        snip = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        summary = (
            H.unescape(re.sub("<.*?>", "", snip.group(1))).strip()[:200]
            if snip
            else ""
        )
        lines.append(f"标题：{title}\n链接：{link}\n摘要：{summary}")

    return "\n\n".join(lines) if lines else "没有找到相关结果。"


# 只把数学函数放进求值环境，绝不暴露内置函数，避免表达式被注入执行
_SAFE_NAMES = {k: getattr(math, k) for k in dir(math) if not k.startswith("_")}
_SAFE_NAMES.update(
    {"abs": abs, "round": round, "min": min, "max": max, "sum": sum, "pow": pow},
)


def calculator(expression: str) -> str:
    """Evaluate a math expression and return the numeric result.

    Args:
        expression: A math expression such as "(12+8)*3" or "sqrt(144)".
    """
    try:
        value = eval(expression, {"__builtins__": {}}, dict(_SAFE_NAMES))
    except Exception as e:  # noqa: BLE001
        return f"计算出错：{type(e).__name__}: {e}"
    return str(value)


# 搜索和计算都是只读操作，直接放行，不在终端里每次弹确认
AUTO_ALLOW = PermissionDecision(
    behavior=PermissionBehavior.ALLOW,
    message="只读工具，允许自动执行。",
)



def get_current_time() -> str:
    """Get the current date and time.

    Args:
        None
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def main() -> None:
    """Build the agent and ask it one question."""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise RuntimeError("请先设置 DEEPSEEK_API_KEY 环境变量。")

    toolkit = Toolkit(
        tools=[
            FunctionTool(web_search, is_read_only=True, permission=AUTO_ALLOW),
            FunctionTool(calculator, is_read_only=True, permission=AUTO_ALLOW),
            FunctionTool(get_current_time, is_read_only=True, permission=AUTO_ALLOW),
        ],
    )

    agent = Agent(
        name="小助手",
        system_prompt=(
            "你是一个严谨的助手。遇到可能过时或你不确定的信息，先调用 "
            "web_search 查证；凡涉及数字计算，必须调用 calculator，"
            "不要自己心算。回答时说明信息来自哪条搜索结果。"

        ),
        model=DeepSeekChatModel(
            credential=DeepSeekCredential(
                api_key=api_key,
                base_url="https://api.deepseek.com",
            ),
            model="deepseek-chat",
            stream=True,
        ),
        toolkit=toolkit,
    )

    question = (
        "现在几点了？帮我算一下再过 90 分钟是几点。"
        "北京到上海高铁大概多久，如果我每周往返一次，一年在路上的时间是多少小时"
    )
    msg = Msg(name="用户", role="user", content=[TextBlock(text=question)])

    # 流式打印，顺便把智能体调用了哪个工具暴露出来
    print(f"\n[你] {question}\n\n[小助手] ", end="")
    async for evt in agent.reply_stream(msg):
        if evt.type == EventType.TOOL_CALL_START:
            print(f"\n  -> 调用工具：{evt.tool_call_name}", end="")
        elif evt.type == EventType.TOOL_RESULT_START:
            print(f"  (已完成 {evt.tool_call_name})\n[小助手] ", end="")
        elif evt.type == EventType.TEXT_BLOCK_DELTA:
            print(evt.delta, end="")
    print()


if __name__ == "__main__":
    asyncio.run(main())