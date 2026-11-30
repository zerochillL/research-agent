# -*- coding: utf-8 -*-
"""阶段 3 产出：一个带 RAG、记忆、多工具编排的资料研究 Agent。

它做四件事：
1. 搜索互联网拿候选资料（web_search）
2. 从本地知识库里检索（search_knowledge，RAG 全链路）
3. 精算数字（calculator）
4. 记住你的偏好，下次自动带上（AgenticMemoryMiddleware）

运行：
    powershell -ExecutionPolicy Bypass -File .\run_researcher.ps1
"""
import asyncio
import hashlib
import html as H
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import Counter

from agentscope.agent import Agent
from agentscope.credential import DeepSeekCredential
from agentscope.embedding import EmbeddingModelBase, EmbeddingResponse
from agentscope.event import EventType
from agentscope.message import Msg, TextBlock
from agentscope.middleware import AgenticMemoryMiddleware
from agentscope.model import DeepSeekChatModel
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.rag import (
    ApproxTokenChunker,
    KnowledgeBase,
    QdrantStore,
    TextParser,
)
from agentscope.tool import FunctionTool, Toolkit

HERE = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(HERE, "docs")
MEMORY_ROOT = os.path.join(HERE, "memory")

# 切片参数：可以先不写，用环境变量做对比实验
#   $env:CHUNK_SIZE="1000"; python research_agent.py "问题"
CHUNK_SIZE = int(os.environ.get("CHUNK_SIZE", "200"))
CHUNK_OVERLAP = int(os.environ.get("CHUNK_OVERLAP", str(max(8, CHUNK_SIZE // 6))))

# ============================================================
# 第一部分：工具定义
# ============================================================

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


# ============================================================
# 第二部分：RAG —— 离线向量化（无需付费 embedding 接口）
# ============================================================


def _tokens(text: str) -> list[str]:
    """中英混合分词：英文按单词切，中文按单字 + 二元组切。"""
    text = text.lower()
    words = re.findall(r"[a-z0-9_]+", text)
    chars = re.findall(r"[\u4e00-\u9fff]", text)
    bigrams = ["".join(p) for p in zip(chars, chars[1:])]
    return words + bigrams + chars


class HashEmbedding(EmbeddingModelBase[str]):
    """把文本映射成固定维度的稀疏哈希向量。

    这不是真正的语义向量——它靠字面重合度算相似度。优点是零成本、
    离线可跑，能把 RAG 全链路演示清楚；缺点是同义词检索不到。
    生产环境请换成 DashScope / OpenAI 的 embedding 模型。
    """

    def __init__(self, dimensions: int = 512) -> None:
        super().__init__(
            credential=DeepSeekCredential(
                api_key="offline",
                base_url="https://api.deepseek.com",
            ),
            model="hash-embedding",
            dimensions=dimensions,
            parameters=None,
            context_size=8192,
            batch_size=64,
            max_retries=0,
            retry_delay=0.0,
        )

    async def _call_api(self, inputs, **kwargs):
        """Hash every token into a bucket, then L2-normalise."""
        vectors = []
        for text in inputs:
            vec = [0.0] * self.dimensions
            for tok, cnt in Counter(_tokens(str(text))).items():
                h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
                sign = 1.0 if (h >> 16) % 2 == 0 else -1.0
                vec[h % self.dimensions] += sign * (1.0 + math.log(cnt))
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            vectors.append([v / norm for v in vec])
        return EmbeddingResponse(embeddings=vectors)


# ============================================================
# 第三部分：关键词召回 —— 混合检索的另一条路
# ============================================================


def _keyword_score(query: str, text: str) -> float:
    """粗略的关键词重合度，用于和向量分数融合。"""
    q = set(_tokens(query))
    if not q:
        return 0.0
    d = Counter(_tokens(text))
    hit = sum(1 for t in q if t in d)
    return hit / len(q)


# ============================================================
# 第四部分：组装知识库 + 检索工具
# ============================================================


async def build_knowledge() -> tuple[KnowledgeBase, object, list[str]]:
    """建索引：读 docs 目录 → 切片 → 向量化 → 入向量库。"""
    store = QdrantStore(location=":memory:")
    await store.__aenter__()

    kb = KnowledgeBase(
        name="research-kb",
        description=(
            "本地资料库，包含用户整理的文档。当问题涉及这些文档里的"
            "具体内容时，应优先检索这里。"
        ),
        embedding_model=HashEmbedding(dimensions=512),
        vector_store=store,
        collection="research",
    )

    parser = TextParser()
    chunker = ApproxTokenChunker(
        parameters=ApproxTokenChunker.Parameters(
            chunk_size=CHUNK_SIZE,
            overlap=CHUNK_OVERLAP,
        ),
    )

    names = []
    if os.path.isdir(DOCS_DIR):
        for fn in sorted(os.listdir(DOCS_DIR)):
            path = os.path.join(DOCS_DIR, fn)
            if not os.path.isfile(path):
                continue
            if not fn.lower().endswith((".md", ".txt")):
                continue
            with open(path, "rb") as f:
                raw = f.read()
            sections = await parser.parse(file=raw, filename=fn)
            chunks = await chunker.chunk(sections)
            await kb.insert_document(chunks, document_metadata={"filename": fn})
            names.append(f"{fn}({len(chunks)}片)")
    return kb, store, names


async def make_search_tool(kb: KnowledgeBase):
    """生成一个绑定了知识库的检索工具（混合检索 + 重排）。"""

    async def search_knowledge(query: str, top_k: int = 4) -> str:
        """Search the local knowledge base and return the best chunks.

        Args:
            query: The question or keywords to look up.
            top_k: How many chunks to return, at most 8.
        """
        # 第一路：向量召回（取多一点，给重排留空间）
        vec_hits = await kb.search(queries=[query], top_k=max(top_k * 3, 9))

        # 第二路：关键词召回，对同一批候选加权
        # 真正的混合检索应该是两路各自独立召回再融合，
        # 这里简化成"向量召回后按关键词重排"，便于理解。
        scored = []
        for r in vec_hits:
            text = r.chunk.content.text if isinstance(r.chunk.content, TextBlock) else ""
            kw = _keyword_score(query, text)
            fused = 0.6 * float(r.score) + 0.4 * kw
            scored.append((fused, text, r.chunk.source))

        # 重排：按融合分数降序，取前 top_k
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[: min(top_k, 8)]
        if not top:
            return "知识库里没有找到相关内容。可能需要在 docs 目录补充资料。"

        out = []
        for i, (score, text, source) in enumerate(top, start=1):
            body = text.replace("\n", " ").strip()[:500]
            out.append(f"[{i}] 来源={source} 相关度={score:.3f}\n{body}")
        return "\n\n".join(out)

    return FunctionTool(
        search_knowledge,
        is_read_only=True,
        permission=PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="只读检索，允许自动执行。",
        ),
    )


# ============================================================
# 第五部分：主流程
# ============================================================

SYSTEM_PROMPT = """你是一名严谨的资料研究员。工作原则：

1. 涉及本地资料的具体事实（数字、条款、结论），先调用 search_knowledge 查证；
2. 本地查不到或需要最新信息时，调用 web_search；
3. 任何数字运算必须调用 calculator，不要心算；
4. 回答必须给出依据：本地资料标注文档名，网络资料标注链接；
5. 找不到依据就明说"没有查到"，绝不编造。

输出格式：
- 先给结论
- 再列依据（每条注明来源）
- 最后用「不确定项」标出你没有把握的地方"""


async def main() -> None:
    """Build the researcher agent and run one research question."""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not api_key:
        raise RuntimeError("请先设置 DEEPSEEK_API_KEY（或使用 run_researcher.ps1）。")

    print("[准备] 正在建立本地知识库索引...")
    kb, store, doc_names = await build_knowledge()
    if doc_names:
        print(f"[准备] 已索引 {len(doc_names)} 份文档: {', '.join(doc_names)}")
    else:
        print(f"[准备] docs 目录为空，先放几份 .md 或 .txt 进去效果更好")

    toolkit = Toolkit(
        tools=[
            FunctionTool(
                web_search,
                is_read_only=True,
                permission=PermissionDecision(
                    behavior=PermissionBehavior.ALLOW,
                    message="只读搜索，允许自动执行。",
                ),
            ),
            await make_search_tool(kb),
            FunctionTool(
                calculator,
                is_read_only=True,
                permission=PermissionDecision(
                    behavior=PermissionBehavior.ALLOW,
                    message="只读计算，允许自动执行。",
                ),
            ),
        ],
    )

    os.makedirs(MEMORY_ROOT, exist_ok=True)
    agent = Agent(
        name="研究员",
        system_prompt=SYSTEM_PROMPT,
        model=DeepSeekChatModel(
            credential=DeepSeekCredential(
                api_key=api_key,
                base_url="https://api.deepseek.com",
            ),
            model="deepseek-chat",
            stream=True,
        ),
        toolkit=toolkit,
        # 长期记忆：智能体自己决定记什么，写在 Memory/MEMORY.md 里
        middlewares=[
            AgenticMemoryMiddleware(workdir=MEMORY_ROOT),
        ],
    )

    # 命令行传问题可覆盖默认问题：
    #   python research_agent.py "重排序为什么性价比高"
    question = sys.argv[1] if len(sys.argv) > 1 else (
        "帮我查一下北京到上海的高铁要多久、票价大概多少，"
        "然后算一下如果每周往返一次，一年在路上多少小时。"
        "请给出依据。"
    )

    print(f"\n[你] {question}\n")
    msg = Msg(name="用户", role="user", content=[TextBlock(text=question)])
    print("[研究员] ", end="")
    async for evt in agent.reply_stream(msg):
        if evt.type == EventType.TOOL_CALL_START:
            print(f"\n  -> 调用工具：{evt.tool_call_name}", end="")
        elif evt.type == EventType.TOOL_RESULT_START:
            print(f"   ({evt.tool_call_name} 完成)\n[研究员] ", end="")
        elif evt.type == EventType.TEXT_BLOCK_DELTA:
            print(evt.delta, end="")
    print("\n")

    await store.__aexit__(None, None, None)
    print(f"[记忆] 已写入 {MEMORY_ROOT}，下次运行会自动读取")


if __name__ == "__main__":
    asyncio.run(main())