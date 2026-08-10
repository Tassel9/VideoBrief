"""
BM25 关键词索引 — 构建、更新、持久化。

与 ChromaDB 向量索引并存，提供精确术语匹配能力。
用于 HybridRetriever 的词法召回路径。

依赖: rank-bm25, jieba
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    from rank_bm25 import BM25Okapi
except ImportError:
    BM25Okapi = None  # type: ignore

try:
    import jieba
except ImportError:
    jieba = None  # type: ignore


def _chinese_tokenize(text: str) -> List[str]:
    """中文分词 + 英文空格分词，过滤纯标点。"""
    if jieba is None:
        tokens: List[str] = []
        for part in re.findall(r"[A-Za-z0-9_\-.]+|[\u4e00-\u9fff]+", text or ""):
            part = part.strip()
            if not part:
                continue
            tokens.append(part)
            if re.fullmatch(r"[\u4e00-\u9fff]+", part) and len(part) > 2:
                tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
        return tokens
    tokens = jieba.lcut(text)
    return [
        t.strip() for t in tokens
        if t.strip() and not all(c in '，。！？；：""''（）…—·,.' for c in t)
    ]


class BM25Index:
    """BM25 关键词索引管理器。

    用法:
        idx = BM25Index("./data/bm25/knowledge_base")
        idx.build([{"content": "...", "metadata": {...}}, ...])
        results = idx.search("ZD-2024-003", top_k=5)
    """

    def __init__(self, index_path: str = "./data/bm25/default"):
        self._path = Path(index_path)
        self._bm25: Optional[BM25Okapi] = None
        self._docs: List[str] = []       # 原始文本
        self._metas: List[Dict] = []     # 元数据
        self._load_or_init()

    # ── 构建 ──────────────────────────────────────────────────────────────

    def build(self, documents: List[Dict[str, Any]]) -> int:
        """全量构建 BM25 索引。

        documents: [{"content": "文本内容", "metadata": {...}}, ...]
        返回: 索引的文档数
        """
        self._docs = []
        self._metas = []
        tokenized = []
        for doc in documents:
            content = doc.get("content", "")
            meta = doc.get("metadata", {})
            tokens = _chinese_tokenize(content) or [" "]
            tokenized.append(tokens)
            self._docs.append(content)
            self._metas.append(meta)

        self._bm25 = BM25Okapi(tokenized) if BM25Okapi is not None else None
        self._save()
        logger.info(f"BM25 索引构建完成: {len(tokenized)} 文档 → {self._path}")
        return len(tokenized)

    def add(self, content: str, metadata: Dict[str, Any]) -> None:
        """增量添加单个文档（触发全量重建）。"""
        self._docs.append(content)
        self._metas.append(metadata)
        # BM25Okapi 不支持真正的增量，触发重建
        all_tokenized = [_chinese_tokenize(d) or [" "] for d in self._docs]
        self._bm25 = BM25Okapi(all_tokenized) if BM25Okapi is not None else None
        self._save()

    # ── 检索 ──────────────────────────────────────────────────────────────

    def search(
        self,
        query: str,
        top_k: int = 5,
        *,
        metadata_filter: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """BM25 关键词检索；授权过滤在打分和 Top-K 截断前执行。"""
        if not self._docs:
            return []

        tokens = _chinese_tokenize(query)
        if not tokens:
            return []

        scores = self._bm25.get_scores(tokens) if self._bm25 is not None else self._fallback_scores(tokens)
        if max(scores) <= 0:
            scores = self._fallback_scores(tokens)
        eligible = [
            (index, score)
            for index, score in enumerate(scores)
            if metadata_filter is None or metadata_filter(self._metas[index])
        ]
        max_score = max((score for _, score in eligible), default=0.0)
        max_score = max_score if max_score > 0 else 1.0
        ranked = sorted(eligible, key=lambda x: x[1], reverse=True)[:top_k]
        items = []
        for idx, score in ranked:
            if score <= 0:
                continue
            items.append({
                "content": self._docs[idx],
                "metadata": self._metas[idx],
                "score": round(float(score) / max_score, 4),
                "retrieval_mode": "lexical",
            })
        return items

    def _fallback_scores(self, query_tokens: List[str]) -> List[float]:
        """Dependency-free lexical score used when rank-bm25 is unavailable."""
        scores: List[float] = []
        query_set = set(query_tokens)
        for doc in self._docs:
            doc_tokens = _chinese_tokenize(doc)
            if not doc_tokens:
                scores.append(0.0)
                continue
            doc_set = set(doc_tokens)
            overlap = len(query_set & doc_set)
            contains_bonus = sum(1 for token in query_set if token and token in doc)
            scores.append(float(overlap + contains_bonus))
        return scores

    @property
    def doc_count(self) -> int:
        return len(self._docs)

    # ── 持久化 ────────────────────────────────────────────────────────────

    def _save(self) -> None:
        self._path.mkdir(parents=True, exist_ok=True)
        data = {"docs": self._docs, "metas": self._metas}
        with open(self._path / "bm25_docs.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def _load_or_init(self) -> None:
        index_file = self._path / "bm25_docs.json"
        if not index_file.exists():
            return
        with open(index_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        self._docs = data.get("docs", [])
        self._metas = data.get("metas", [])
        if self._docs:
            tokenized = [_chinese_tokenize(d) or [" "] for d in self._docs]
            self._bm25 = BM25Okapi(tokenized) if BM25Okapi is not None else None
            logger.info(f"BM25 索引已加载: {len(self._docs)} 文档")
