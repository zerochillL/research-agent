# -*- coding: utf-8 -*-
"""切片大小对比实验：同一个问题，同样的检索逻辑，只改 chunk_size。

用法：
    .venv\\Scripts\\python.exe chunk_compare.py
    .venv\\Scripts\\python.exe chunk_compare.py "重排序为什么性价比高"

它做三件事：
1. 用 chunk_size=200 建一次索引，打印切片总数和每片长度
2. 用 chunk_size=1000 建一次索引，同样打印
3. 对同一个问题，各返回前 3 条，让你直观看碎片粒度差别

注意：这里不调用大模型，所以零成本、结果可复现。
"""
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 复用 research_agent.py 里已有的实现，保证和正式脚本逻辑一致
from research_agent import (  # noqa: E402
    DOCS_DIR,
    HashEmbedding,
    _keyword_score,
)
from agentscope.rag import (  # noqa: E402
    ApproxTokenChunker,
    KnowledgeBase,
    QdrantStore,
    TextParser,
)

QUESTION = "重排序为什么是性价比最高的优化"
TOP_K = 3


async def build(chunk_size: int, overlap: int):
    """按给定切片参数建索引，返回 (kb, store, 每片字符长度列表)。"""
    store = QdrantStore(location=":memory:")
    await store.__aenter__()

    kb = KnowledgeBase(
        name=f"cmp-{chunk_size}",
        description="对比实验用知识库",
        embedding_model=HashEmbedding(dimensions=512),
        vector_store=store,
        collection="cmp",
    )

    parser = TextParser()
    chunker = ApproxTokenChunker(
        parameters=ApproxTokenChunker.Parameters(
            chunk_size=chunk_size,
            overlap=overlap,
        ),
    )

    sizes = []
    for fn in sorted(os.listdir(DOCS_DIR)):
        path = os.path.join(DOCS_DIR, fn)
        if not os.path.isfile(path) or not fn.lower().endswith((".md", ".txt")):
            continue
        with open(path, "rb") as f:
            raw = f.read()
        sections = await parser.parse(file=raw, filename=fn)
        chunks = await chunker.chunk(sections)
        await kb.insert_document(chunks, document_metadata={"filename": fn})
        for c in chunks:
            text = c.content.text if hasattr(c.content, "text") else ""
            sizes.append(len(text))

    return kb, store, sizes


async def search(kb, query: str, top_k: int = 3):
    """与 research_agent.py 中 search_knowledge 完全一致的两路融合逻辑。"""
    vec_hits = await kb.search(queries=[query], top_k=max(top_k * 3, 9))
    scored = []
    for r in vec_hits:
        text = getattr(r.chunk.content, "text", "") or ""
        kw = _keyword_score(query, text)
        fused = 0.6 * float(r.score) + 0.4 * kw
        scored.append((fused, text, r.chunk.source))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[:top_k]


async def one_round(chunk_size: int, overlap: int, query: str):
    print("=" * 72)
    print(f"chunk_size = {chunk_size}  token，overlap = {overlap}")
    print("=" * 72)

    kb, store, sizes = await build(chunk_size, overlap)
    print(f"[索引] 切片总数：{len(sizes)} 片")
    if sizes:
        print(f"[索引] 每片字符数：{sizes}")
        print(f"[索引] 平均 {sum(sizes) / len(sizes):.0f} 字，"
              f"最短 {min(sizes)} 字，最长 {max(sizes)} 字")

    print(f"\n[提问] {query}")
    hits = await search(kb, query, TOP_K)
    for i, (score, text, source) in enumerate(hits, 1):
        body = text.replace("\n", " ").strip()
        print(f"\n  ── 第 {i} 名  相关度 {score:.3f}  "
              f"长度 {len(text)} 字  来源 {source}")
        print(f"     {body[:220]}{'…' if len(body) > 220 else ''}")

    await store.__aexit__(None, None, None)
    print()


async def main():
    q = sys.argv[1] if len(sys.argv) > 1 else QUESTION
    print(f"\n对比问题：{q}\n")
    await one_round(200, 32, q)
    await one_round(1000, 100, q)
    print("=" * 72)
    print("观察要点：看每次返回的『长度』那一行。小切片信息碎，能精确定位到")
    print("某一句话；大切片信息完整，但一段里混了多个主题，相关度分数被摊薄。")
    print("=" * 72)


if __name__ == "__main__":
    asyncio.run(main())
