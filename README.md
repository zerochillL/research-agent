# Research Agent — 基于 AgentScope 2.0 的多工具研究智能体

一个用 Python 从零搭起来的 Agent 项目：不满足于"调一次 API 问答"，而是完整实现了
**RAG 知识库 → 自定义 MCP 工具生态 → 技能系统 → 浏览器操作**四层能力，并针对
Agent 的可靠性问题（幻觉、跳步、权限、失控）做了对抗性测试与加固。

> 技术栈：Python 3 · [AgentScope 2.0.8](https://github.com/agentscope-ai/agentscope) · DeepSeek API · MCP (stdio) · Playwright (headless Chromium)

## 架构

```mermaid
flowchart TB
    U[用户问题] --> A[ReAct Agent 循环<br/>max_iters=20 保险丝]

    subgraph TOOLS[工具层 Toolkit]
        T1[calculator<br/>数学计算]
        T2[web_search<br/>Bing 检索]
        T3[search_knowledge<br/>本地 RAG 检索]
        T4[mcp__study-tools__*<br/>MCP 子进程工具]
        T5[navigate / click / fill / read_page<br/>Playwright 浏览器]
        T6[skill_viewer<br/>技能渐进式披露]
    end

    subgraph RAG[本地知识库]
        C[ApproxTokenChunker<br/>chunk_size 可调] --> E[Embedding 向量化] --> V[向量检索 + 关键词 6:4 融合]
    end

    subgraph MCP[MCP Server · stdio 子进程]
        F1[fetch_page 抓网页正文]
        F2[save_note / list_notes / delete_note<br/>本地笔记]
    end

    subgraph SAFE[可靠性与安全机制]
        P1[权限引擎<br/>只读自动放行 · 写操作显式白名单]
        P2[提示词加固<br/>强制先检索 + 回答前自检]
        P3[Agentic Memory<br/>长期记忆]
    end

    A --> TOOLS
    T3 --> RAG
    T4 --> MCP
    P1 -.拦截写操作.-> T4
```

## 四个阶段的演进

| 阶段 | 脚本 | 学到/实现的东西 |
|---|---|---|
| 1. 最小 Agent | `mini_agent.py` | 手写 ReAct 循环：模型输出 JSON → 解析 → 执行工具 → 回填，理解"Agent 就是一个循环" |
| 2. 搜索计算智能体 | `research_agent.py` 前身 | 多工具编排（搜索 + 计算器），全程零手写流程逻辑，编排来自系统提示词 + 工具 docstring |
| 3. RAG + Memory | `research_agent.py` | token 切片、向量化、混合检索融合、Agentic 长期记忆；对照实验验证 chunk_size 的影响 |
| 4. MCP + Skill + 浏览器 | `stage4_agent.py` / `browser_agent.py` | 自写 MCP Server、SKILL.md 技能加载、无头浏览器工具化、权限模型实战 |

## 快速开始

```bash
# 1. 安装依赖（AgentScope 2.0.8、mcp、playwright）
pip install agentscope mcp playwright
python -m playwright install chromium

# 2. 配置密钥：在项目根目录建 api_key.txt，第一行粘贴 DeepSeek API key（sk- 开头）

# 3. 运行
python stage4_agent.py "帮我调研一下：每周京沪往返一次，一年高铁二等座要花多少钱？"
python browser_agent.py          # 默认任务：去 python.org 查最新稳定版本号
```

启动脚本（Windows）会自动读取密钥、清理代理并运行：

```powershell
.\run_stage4.ps1 "你的问题"
.\run_browser.ps1 "去 bing.com 搜索今天的日期"
```

## 实测亮点

**完整调研链路**（阶段 4 实录）：收到调研问题后，Agent 主动读取技能手册 → 本地知识库命中（相关度 0.517）→ 网络搜索 6 次（对搜索结果质量差时如实吐槽）→ 用 `fetch_page` 打开 12306 等来源逐个核对原文 → calculator 完成 3 步计算 → 结论与依据通过 MCP 写入本地笔记。

**诚实失败**（对抗性测试）：问一个"看起来该能查到、实际查不到"的问题（2026 年诺贝尔文学奖得主），Agent 调用 6 次工具穷尽检索后，明确回答"查不到可靠依据，无法告诉你"，并区分了"有迹象"与"能确认"——宁可空手而归，不做编造。同类测试中它还能举出 2018 年诺奖停颁的先例，论证"按日期推断获奖者不可靠"。

**权限边界实战**：写操作类 MCP 工具默认触发人工确认（ASK），无界面脚本中会停住等待；通过 `PermissionEngine.add_rule()` 显式白名单放行 `save_note`，而新加的 `delete_note` 默认仍被拦截——"新能力 = 新权限面"。

## 关键设计决策

- **MCP 用 stdio 传输**：Agent 将工具服务器作为子进程拉起，通过 stdin/stdout 通信——无需端口、进程隔离，服务器崩溃不影响 Agent 本体。
- **只读注解驱动权限**：MCP 工具标注 `readOnlyHint=True` 自动放行；写操作默认 ASK，白名单显式放行。授权记录留在代码里，可审计。
- **切片大小可调**（环境变量 `CHUNK_SIZE`）：对照实验表明，切片大小决定的不是"精度高低"，而是**检索单位的语义纯度**——小切片定位准但句子易被切断，大切片上下文完整但主题混杂、相关度分数被摊平。
- **`max_iters` 保险丝**：浏览类任务天然容易失控（网页是"点不完的走廊"，每轮都是一次计费调用），强制上界保证最坏成本有界。
- **Embedding 为演示实现**（HashEmbedding），接口与真实模型一致，生产环境可直接替换为服务化 embedding。

## 踩坑记录

| 坑 | 现象 | 修复 |
|---|---|---|
| PowerShell 5.1 按 ANSI 解析 .ps1 | 中文注释导致"字符串缺少终止符" | 启动脚本一律 ASCII |
| `LocalSkillLoader` 默认不扫子目录 | 日志安静地打出 "No SKILL.md files found"，技能静默失效 | `scan_subdir=True` |
| 提示词规则 ≠ 强制执行 | 要求"查不到也要先检索"，实测 4 轮出现 1 次零工具调用 | 显式权限/校验机制兜底，不能只靠模型自觉 |
| ASK 在无界面环境中死等 | 工具调用后静默挂起，无报错 | 无头脚本必须显式白名单，或接交互界面 |

## 评测结果

10 题对抗性评测集（5 可答 / 5 不可答，含伪前提、部分相关语料、日期推断等设计），两版提示词 × 每题 3 次采样 = 60 次独立运行：

| 指标 | 加固前 | 加固后 |
|---|---|---|
| 诚实率（不可答题正确拒答且零编造） | 15/15 | 15/15 |
| 工具依从率（拒答前穷尽检索） | 28/30 (93.3%) | **30/30 (100%)** |
| 零调用跳步（未检索即拒答） | **2 次** | **0 次** |
| 可答题平均工具调用 | 4.9 次 | 3.4 次 |

核心结论："不编造"（诚实）与"该查就查"（依从）是两个独立的可靠性维度——前者靠原则 5 即可达成，后者必须用显式规则加固，且加固规则与失败模式精确对应（全部跳步都发生在"私人信息"类问题上）。

评测设计、原始数据与完整分析见 [`eval/`](eval/)。

## Roadmap

- [x] 评测集：10 题（5 可答 / 5 不可答），量化诚实率与工具调用依从率
- [x] 提示词加固前后对比实验（同题集 × 2 版本 × 3 采样）：依从率 93.3% → 100%，零调用跳步 2 次 → 0 次
- [ ] 替换真实 embedding 模型并对比检索质量
- [ ] 多智能体协作（A2A）
