"""
构建 BM25 索引的 CLI 脚本。

用法:
    python scripts/build_bm25_index.py                         # 全量构建
    python scripts/build_bm25_index.py --collection documents   # 指定 collection
    python scripts/build_bm25_index.py --help
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

# 项目路径
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# ── 日志 ──────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("build_bm25")


async def build_collection(collection_name: str, index_dir: str) -> int:
    """从 ChromaDB collection 提取文档并构建 BM25 索引。"""
    from mcp.bm25_index import BM25Index
    from api.main import _get_chroma_client  # 复用工厂函数

    try:
        client = _get_chroma_client()
        collection = client.get_collection(collection_name)
        data = collection.get(include=["documents", "metadatas"])
    except Exception as exc:
        logger.error(f"获取 collection '{collection_name}' 失败: {exc}")
        return 0

    if not data or not data.get("documents"):
        logger.warning(f"collection '{collection_name}' 无文档")
        return 0

    documents = []
    docs = data["documents"]
    metas = data.get("metadatas") or [{}] * len(docs)
    for i, (doc, meta) in enumerate(zip(docs, metas)):
        if doc and doc.strip():
            documents.append({"content": doc, "metadata": meta or {}})

    if not documents:
        logger.warning(f"collection '{collection_name}' 无有效文档内容")
        return 0

    idx = BM25Index(index_dir)
    count = idx.build(documents)
    logger.info(f"✅ BM25 索引构建完成: '{collection_name}' → {count} 文档 → {index_dir}")
    return count


async def main() -> None:
    parser = argparse.ArgumentParser(description="构建 BM25 索引")
    parser.add_argument(
        "--collection", "-c",
        default="knowledge_base",
        help="ChromaDB collection 名称 (默认: knowledge_base)",
    )
    parser.add_argument(
        "--index-dir", "-o",
        default=None,
        help="BM25 索引输出目录 (默认: ./data/bm25/<collection>)",
    )
    parser.add_argument(
        "--all-collections", "-a",
        action="store_true",
        help="构建所有可用 collection",
    )
    args = parser.parse_args()

    collections_to_build = ["knowledge_base", "documents"]

    if args.all_collections:
        pass  # 使用默认列表
    elif args.collection:
        collections_to_build = [args.collection]

    total = 0
    for col in collections_to_build:
        idx_dir = args.index_dir or os.path.join(PROJECT_ROOT, "data", "bm25", col)
        try:
            count = await build_collection(col, idx_dir)
            total += count
        except Exception as exc:
            logger.error(f"❌ 构建 '{col}' 失败: {exc}")

    logger.info(f"总计索引 {total} 文档")

if __name__ == "__main__":
    asyncio.run(main())
