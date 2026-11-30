# -*- coding: utf-8 -*-
"""阶段 4 产出：在阶段 3 的研究 Agent 上叠加 MCP + Skill。

在阶段 3（RAG + 记忆 + 多工具）基础上新增两样：
1. MCP：通过 stdio 挂载自写的 `mcp_server_notes.py`，多出 3 个工具
   （fetch_page / list_notes / save_note），工具名前缀 mcp__study-tools__
2. Skill：挂载 `skills/research-method/SKILL.md` 调研手册。
   注意：Skill 不是工具，agent 先看到技能清单，要用时自己调 skill_viewer 读全文。

运行：
    powershell -ExecutionPolicy Bypass -File .\run_stage4.ps1
    # 或带问题：
    .\run_stage4.ps1 "打开 https://www.python.org 看看最新稳定版是几"
"""
import asyncio
import os
import sys

from agentscope.agent import Agent
from agentscope.credential import DeepSeekCredential
from agentscope.event import EventType
from agentscope.mcp import MCPClient, StdioMCPConfig
from agentscope.message import Msg, TextBlock
from agentscope.middleware import AgenticMemoryMiddleware
from agentscope.model import DeepSeekChatModel
from agentscope.permission import (
    PermissionBehavior,
    PermissionDecision,
    PermissionRule,
)
from agentscope.skill import LocalSkillLoader
from agentscope.tool import FunctionTool, Toolkit

# 复用阶段 3 的全部成果：RAG 组件、三个老工具
from research_agent import (
    MEMORY_ROOT,
    build_knowledge,
    calculator,
    make_search_tool,
    web_search,
)

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(HERE, "skills")
PY_EXE = os.path.join(os.path.dirname(HERE), ".venv", "Scripts", "python.exe")

ALLOW = PermissionDecision(
    behavior=PermissionBehavior.ALLOW,
    message="只读工具，允许自动执行。",
)

# 阶段 3 的 5 条原则（v0.3 评测的 baseline 版仅含这部分）
SYSTEM_PROMPT_BASE = """你是一名严谨的资料研究员。工作原则：

1. 涉及本地资料的具体事实（数字、条款、结论），先调用 search_knowledge 查证；
2. 本地查不到或需要最新信息时，调用 web_search；搜索摘要不足以支撑结论时，
   调用 mcp__study-tools__fetch_page 打开网页原文确认；
3. 任何数字运算必须调用 calculator，不要心算；
4. 回答必须给出依据：本地资料标注文档名，网络资料标注链接；
5. 找不到依据就明说"没有查到"，绝不编造。

你还挂载了一个技能包（research-method，深度调研手册）。遇到多步骤的复杂调研
问题时，先用 skill_viewer 读取它的完整内容，然后按手册流程执行。

输出格式：
- 先给结论
- 再列依据（每条注明来源）
- 最后用「不确定项」标出你没有把握的地方"""

# 新加的 6、7 条（hardened 版追加）：治"偷懒跳步"和"幻觉"
SYSTEM_PROMPT_RULES_67 = """
6. 即使你判断查不到，也必须先调用 search_knowledge 一次并说明检索结果，
   不允许凭常识直接断言"没有查到"；
7. 回答前自检：你说的每个数字和姓名，是否都能在工具返回内容里找到原文？
   找不到就删掉，或标为"未查到"。"""

# 评测开关：EVAL_VARIANT=baseline 跑加固前版本，其余（默认）为加固后版本
_eval_variant = os.environ.get("EVAL_VARIANT", "hardened")
SYSTEM_PROMPT_V4 = SYSTEM_PROMPT_BASE + (
    SYSTEM_PROMPT_RULES_67 if _eval_variant == "hardened" else ""
)


async def main() -> None:
    """Build the stage-4 agent: RAG + MCP + Skill + memory."""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise RuntimeError("请先设置 DEEPSEEK_API_KEY（或使用 run_stage4.ps1）。")

    # ---- 1. RAG 知识库（阶段 3 原样复用） ----
    print("[准备] 正在建立本地知识库索引...")
    kb, store, doc_names = await build_knowledge()
    if doc_names:
        print(f"[准备] 已索引 {len(doc_names)} 份文档: {', '.join(doc_names)}")

    # ---- 2. MCP：把自写的 server 挂进来 ----
    print("[准备] 正在连接 MCP server (study-tools)...")
    mcp_client = MCPClient(
        name="study-tools",
        is_stateful=True,  # stdio 连接必须用有状态模式
        mcp_config=StdioMCPConfig(
            command=PY_EXE,
            args=[os.path.join(HERE, "mcp_server_notes.py")],
            cwd=HERE,
        ),
    )
    await mcp_client.connect()
    mcp_tools = await mcp_client.list_tools()
    print("[准备] MCP 工具已注册:")
    for t in mcp_tools:
        ro = "只读" if getattr(t, "is_read_only", False) else "写/需确认"
        print(f"    - {t.name}  [{ro}]")

    # ---- 3. 组装 Toolkit：老工具 + MCP + Skill ----
    toolkit = Toolkit(
        tools=[
            FunctionTool(web_search, is_read_only=True, permission=ALLOW),
            await make_search_tool(kb),
            FunctionTool(calculator, is_read_only=True, permission=ALLOW),
        ],
        mcps=[mcp_client],
        # scan_subdir=True：技能放在 skills/<名字>/SKILL.md 子目录里，
        # 不开这个开关 loader 只扫 skills/ 本层，什么都找不到
        skills_or_loaders=[LocalSkillLoader(SKILLS_DIR, scan_subdir=True)],
    )

    # ---- 4. 创建 Agent（带长期记忆，同阶段 3） ----
    os.makedirs(MEMORY_ROOT, exist_ok=True)
    agent = Agent(
        name="研究员4",
        system_prompt=SYSTEM_PROMPT_V4,
        model=DeepSeekChatModel(
            credential=DeepSeekCredential(
                api_key=api_key,
                base_url="https://api.deepseek.com",
            ),
            model="deepseek-chat",
            stream=True,
        ),
        toolkit=toolkit,
        middlewares=[AgenticMemoryMiddleware(workdir=MEMORY_ROOT)],
    )

    # ---- 权限边界：显式放行规则 ----
    # MCP 写操作默认 ASK（无界面脚本会卡在"等待确认"）。
    # 这里把 save_note 加进白名单：权限 = 默认收紧 + 按需显式放行。
    # 规则匹配按工具名，rule_content=None 表示不过滤参数、放行全部调用。
    agent._engine.add_rule(PermissionRule(
        tool_name="mcp__study-tools__save_note",
        rule_content=None,
        behavior=PermissionBehavior.ALLOW,
        source="userSettings",
    ))

    question = sys.argv[1] if len(sys.argv) > 1 else (
        "帮我查一下北京到上海的高铁要多久、票价大概多少，"
        "然后算一下如果每周往返一次，一年在路上多少小时。"
        "请给出依据。"
    )

    print(f"\n[你] {question}\n")
    msg = Msg(name="用户", role="user", content=[TextBlock(text=question)])
    print("[研究员4] ", end="")
    try:
        async for evt in agent.reply_stream(msg):
            if evt.type == EventType.TOOL_CALL_START:
                print(f"\n  -> 调用工具：{evt.tool_call_name}", end="")
            elif evt.type == EventType.TOOL_RESULT_START:
                print(f"   ({evt.tool_call_name} 完成)\n[研究员4] ", end="")
            elif evt.type == EventType.TEXT_BLOCK_DELTA:
                print(evt.delta, end="")
    finally:
        print("\n")
        await mcp_client.close()
        await store.__aexit__(None, None, None)
        print("[退出] MCP 连接与知识库已关闭")


if __name__ == "__main__":
    asyncio.run(main())
