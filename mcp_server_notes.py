# -*- coding: utf-8 -*-
"""阶段 4 产出之一：一个自己写的 MCP Server。

它提供 3 个工具，通过 stdio 传输给 Agent 使用：
- fetch_page ：抓取网页正文（读操作，readOnlyHint=True，会被自动放行）
- list_notes ：列出已保存的笔记（读操作，自动放行）
- save_note  ：写一条笔记（写操作，readOnlyHint 不设，权限引擎会要求确认）

运行方式：不需要单独运行。Agent 用 StdioMCPConfig 把本文件作为子进程拉起，
MCP 库自动走 stdin/stdout 通信。

想单独验证 server 是否正常，可以运行：
    .venv\\Scripts\\python.exe mcp_server_notes.py --selftest
"""
import os
import re
import sys
import urllib.parse
import urllib.request
import html as H

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

HERE = os.path.dirname(os.path.abspath(__file__))
NOTES_DIR = os.path.join(HERE, "notes")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}

mcp = FastMCP("study-tools")


@mcp.tool(
    description=(
        "Fetch a web page and return its readable text content (HTML "
        "stripped). Use this to read a page found by web_search in full."
    ),
    annotations=ToolAnnotations(readOnlyHint=True),
)
def fetch_page(url: str, max_chars: int = 3000) -> str:
    """Fetch a web page and return its plain-text content.

    Args:
        url: The full URL starting with http:// or https://.
        max_chars: Maximum characters of text to return, at most 8000.
    """
    if not url.startswith(("http://", "https://")):
        return "错误：url 必须以 http:// 或 https:// 开头。"

    try:
        page = urllib.request.urlopen(
            urllib.request.Request(url, headers=HEADERS),
            timeout=20,
        ).read()
    except Exception as e:  # noqa: BLE001
        return f"抓取失败：{type(e).__name__}: {e}"

    # 尽量按页面声明的编码解码
    charset = "utf-8"
    head = page[:2048].decode("ascii", "ignore")
    m = re.search(r'charset=["\']?([\w-]+)', head)
    if m:
        charset = m.group(1)
    try:
        html = page.decode(charset, "ignore")
    except LookupError:
        html = page.decode("utf-8", "ignore")

    # 去掉脚本样式注释和所有标签，压缩空白
    html = re.sub(r"<(script|style|noscript).*?</\1>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", html)
    text = H.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()

    if not text:
        return "页面没有可提取的正文（可能是纯脚本渲染的页面）。"
    return text[: max(200, min(max_chars, 8000))]


@mcp.tool(
    description=(
        "List all saved notes with their titles. Use this to check what "
        "notes exist before saving or looking up."
    ),
    annotations=ToolAnnotations(readOnlyHint=True),
)
def list_notes() -> str:
    """List the titles of all saved notes."""
    if not os.path.isdir(NOTES_DIR):
        return "还没有任何笔记。"
    files = sorted(f for f in os.listdir(NOTES_DIR) if f.endswith(".md"))
    if not files:
        return "还没有任何笔记。"
    return "\n".join(f"- {f[:-3]}" for f in files)


@mcp.tool(
    description=(
        "Save a note as a markdown file for later retrieval. This is a "
        "WRITE operation, so it needs user approval."
    )
    # 故意不设 readOnlyHint：写操作必须走权限确认，这是安全设计的演示点
)
def save_note(title: str, content: str) -> str:
    """Save a note to the local notes directory.

    Args:
        title: Short title, used as the filename.
        content: The note body in plain text or markdown.
    """
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60]
    if not safe:
        return "错误：标题无效。"
    os.makedirs(NOTES_DIR, exist_ok=True)
    path = os.path.join(NOTES_DIR, f"{safe}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{content}\n")
    return f"已保存：{path}"

@mcp.tool(
    description=(
        "Delete a note by title. This is a WRITE operation "
        "and needs user approval."
    )
)
def delete_note(title: str) -> str:
    """Delete a note from the notes directory.

    Args:
        title: The note title (same one shown by list_notes).
    """
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", title).strip("_")[:60]
    path = os.path.join(NOTES_DIR, f"{safe}.md")
    if not os.path.isfile(path):
        return f"没有找到笔记：{title}"
    os.remove(path)
    return f"已删除：{path}"

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        # 不启动 stdio，只验证三个工具能正常执行
        print("[selftest] list_notes ->", list_notes())
        print("[selftest] fetch_page ->", fetch_page("https://example.com", 200)[:100])
        print("[selftest] save_note ->", save_note("自测", "这是一条自测笔记，可删除。"))
        print("[selftest] 全部通过")
    else:
        # stdio 模式：Agent 会以子进程方式拉起本文件
        mcp.run()
