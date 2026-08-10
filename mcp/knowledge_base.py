"""
RAG 知识库 —— 基于 ChromaDB 的真实检索实现。

功能：
  1. 文档导入：将文本切片后存入 ChromaDB（自动生成 Embedding）
  2. 语义检索：根据 query 从知识库中检索最相关的文档片段
  3. 与 MCP 工具框架集成：作为 knowledge_search 工具的真实 handler

ChromaDB 在这里的角色：
  - memory/ 中用于存储对话记忆（情景记忆 + 用户画像）
  - 这里用于存储知识库文档（RAG 检索）
  两者是不同的 collection，互不干扰。
"""
import hashlib
import logging
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    import chromadb
except ModuleNotFoundError:
    chromadb = None  # type: ignore[assignment]

# R-KCR01/02: 复用 document_knowledge_base 的元数据校验与加权函数
from mcp.document_knowledge_base import (
    _apply_authority_boost,
    _validate_metadata_contract,
)

logger = logging.getLogger(__name__)


class KnowledgeBase:
    """
    基于 ChromaDB 的 RAG 知识库。

    ChromaDB 内置了 Embedding 模型（all-MiniLM-L6-v2），
    调用 add() 时自动生成向量，query() 时自动做语义匹配。
    不需要额外调用外部 Embeddings API。
    """

    COLLECTION_NAME = "knowledge_base"

    def __init__(
        self,
        chroma_host: str = "localhost",
        chroma_port: int = 8000,
        chroma_path: str = "./data/chroma",
    ):
        if chromadb is None:
            raise RuntimeError("chromadb is required to initialize KnowledgeBase")

        # 优先连接独立 ChromaDB 服务（服务端内置 embedding 模型，客户端无需下载）
        self._use_server = False
        try:
            self._client = chromadb.HttpClient(host=chroma_host, port=chroma_port)
            self._client.heartbeat()
            self._use_server = True
            logger.info(f"知识库 ChromaDB 已连接: {chroma_host}:{chroma_port}")
        except Exception:
            logger.info(f"知识库 ChromaDB 服务不可用，使用本地模式: {chroma_path}")
            self._client = chromadb.PersistentClient(
                path=chroma_path,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )

        # R-RAG03: 中文 Embedding 支持
        from core.embedding_factory import create_embedding_function
        _ef = create_embedding_function()

        from memory.namespace import collection_name
        self._collection = self._client.get_or_create_collection(
            name=collection_name(self.COLLECTION_NAME),
            metadata={"description": "DocFlow RAG 知识库"},
            embedding_function=_ef,
        )

        # 如果知识库为空，导入默认文档
        if self._collection.count() == 0:
            self._load_default_docs()

    # ── 文档管理 ──────────────────────────────────────────────────────────────

    def add_documents(self, documents: List[Dict[str, str]]) -> int:
        """
        批量导入文档到知识库。

        documents 格式: [{"title": "...", "content": "..."}, ...]
        长文档会自动切片（默认 600 字，60 字 overlap）。
        """
        ids, docs, metas = [], [], []

        created_at = datetime.now().isoformat()
        for doc in documents:
            title   = doc.get("title", "")
            content = doc.get("content", "")
            chunks  = self._chunk_text(content)
            stable_doc_id = doc.get("doc_id") or hashlib.md5(f"{title}:{content[:120]}".encode()).hexdigest()
            file_type = doc.get("file_type", "knowledge")
            doc_date = doc.get("doc_date") or created_at
            version = doc.get("version") or "unknown"
            status = doc.get("status") or "unknown"
            source_authority = doc.get("source_authority") or "unknown"

            # R-KCR01: 元数据校验与规范化
            doc_date, source_authority, version, status = _validate_metadata_contract(
                doc_date=doc_date,
                source_authority=source_authority,
                version=version,
                status=status,
                from_upload_api=False,  # 全局知识库视为系统内置
            )

            for i, chunk in enumerate(chunks):
                chunk_id = hashlib.md5(f"{stable_doc_id}_{i}_{chunk[:50]}".encode()).hexdigest()
                ids.append(chunk_id)
                docs.append(chunk)
                metas.append(self._clean_metadata({
                    "doc_id": stable_doc_id,
                    "title": title,
                    "file_type": file_type,
                    "chunk_index": i,
                    "total_chunks": len(chunks),
                    "created_at": created_at,
                    "doc_date": doc_date,
                    "version": version,
                    "status": status,
                    "source_authority": source_authority,
                    "source_type": "knowledge_chunk",
                }))

        if ids:
            # ChromaDB 会自动生成 Embedding
            self._collection.add(ids=ids, documents=docs, metadatas=metas)
            logger.info(f"知识库导入 {len(ids)} 个文档片段")

        return len(ids)

    def search(self, query: str, top_k: int = 5, min_score: float = 0.3) -> List[Dict[str, Any]]:
        """
        语义检索：根据 query 返回最相关的文档片段。

        ChromaDB 内部自动将 query 转为向量，与存储的文档向量做余弦相似度匹配。
        min_score: 相似度阈值，低于此值的片段被过滤（默认 0.3，通过 RAG_MIN_SIMILARITY_SCORE 环境变量配置）。
        """
        results = self._collection.query(
            query_texts=[query],
            n_results=top_k,
        )

        import os as _os
        threshold = min_score if min_score != 0.3 else float(_os.getenv("RAG_MIN_SIMILARITY_SCORE", "0.3"))

        items = []
        filtered_count = 0
        if results["documents"] and results["documents"][0]:
            for doc, meta, dist in zip(
                results["documents"][0],
                results["metadatas"][0],
                results["distances"][0],
            ):
                score = self._distance_to_similarity(dist)
                if score < threshold:
                    filtered_count += 1
                    continue
                meta = self._metadata_with_defaults(meta or {})
                items.append({
                    "doc_id": meta.get("doc_id", ""),
                    "title":    meta.get("title", ""),
                    "content":  doc,
                    "score":    score,  # ChromaDB 返回距离，转为相似度
                    "raw_similarity_score": score,
                    "retrieval_mode": "vector",
                    "chunk":    meta.get("chunk_index", 0),
                    "file_type": meta.get("file_type", ""),
                    "metadata": dict(meta),
                    "source_authority": meta.get("source_authority", "unknown"),
                    "doc_date": meta.get("doc_date", meta.get("created_at", "")),
                    "version": meta.get("version", "unknown"),
                    "status": meta.get("status", "unknown"),
                    "source_type": meta.get("source_type", "knowledge_chunk"),
                })

        if filtered_count:
            logger.info(f"知识库检索过滤: {filtered_count} 条低于阈值 {threshold}（共召回 {len(items) + filtered_count} 条）")

        # R-KCR02: 权威性 + 时效性加权
        if os.getenv("RAG_AUTHORITY_BOOST_ENABLED", "true").lower() != "false":
            try:
                items = _apply_authority_boost(items, prefer_recent=True)
            except Exception:
                logger.warning("authority boost failed, falling back to original order", exc_info=True)

        return items

    @property
    def doc_count(self) -> int:
        return self._collection.count()

    @staticmethod
    def _distance_to_similarity(distance: Any) -> float:
        """Convert Chroma distance to a bounded similarity score."""
        try:
            dist = float(distance)
        except (TypeError, ValueError):
            return 0.0
        if dist <= 0:
            return 1.0
        return round(1.0 / (1.0 + dist), 4)

    def get_all_documents(self) -> List[Dict[str, Any]]:
        """获取知识库中所有文档（用于构建 BM25 等外部索引）。"""
        if self._collection.count() == 0:
            return []
        results = self._collection.get()
        docs = []
        if results["documents"]:
            for doc, meta in zip(results["documents"], results["metadatas"]):
                docs.append({
                    "content": doc,
                    "metadata": meta or {},
                })
        return docs

    async def search_with_scores(self, query: str, top_k: int = 10) -> List[Dict[str, Any]]:
        """向量检索，返回 HybridRetriever 兼容格式。"""
        items = self.search(query, top_k=top_k, min_score=0.0)
        return [
            {
                "content": item["content"],
                "metadata": item.get("metadata") or {
                    "title": item.get("title", ""),
                    "chunk": item.get("chunk", 0),
                },
                "score": item["score"],
                "raw_similarity_score": item.get("raw_similarity_score", item["score"]),
                "retrieval_mode": item.get("retrieval_mode", "vector"),
            }
            for item in items
        ]

    # ── MCP 工具 handler ─────────────────────────────────────────────────────

    async def search_handler(self, params: Dict[str, Any], context: Any) -> List[Dict]:
        """
        作为 MCP 工具的 handler 注册。

        MCPToolManager.register(Tool(
            name="knowledge_search",
            handler=kb.search_handler,
            ...
        ))
        """
        query = params.get("query", "")
        top_k = params.get("top_k", 5)
        return self.search(query, top_k=top_k)

    # ── 内部方法 ──────────────────────────────────────────────────────────────

    # 已迁移到 core/chunk_utils.chunk_text，保留方法签名用于向后兼容
    def _chunk_text(self, text: str, chunk_size: int = 600, chunk_overlap: int = 60) -> List[str]:
        from core.chunk_utils import chunk_text as _ct
        return _ct(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    def _load_default_docs(self) -> None:
        """导入默认知识库文档（DocFlow 文档处理场景）。"""
        default_docs = [
            {
                "title": "文档摘要规范",
                "content": (
                    "文档摘要应覆盖核心主题、关键结论、重要数据和后续行动。"
                    "摘要不应引入原文没有的信息。"
                    "对于项目文档，摘要需要说明目标、范围、当前状态、风险和待办事项。"
                    "对于制度文档，摘要需要说明适用对象、关键约束和执行流程。"
                ),
            },
            {
                "title": "关键词抽取规范",
                "content": (
                    "关键词抽取需要优先识别文档主题词、业务实体、时间节点、责任人、系统名称和风险术语。"
                    "实体可以包括项目名、部门、人员、产品、接口、数据指标和流程节点。"
                    "关键词结果应保持简洁，避免输出过多泛化词。"
                ),
            },
            {
                "title": "文档问答引用规范",
                "content": (
                    "文档问答应优先基于检索到的文档片段回答。"
                    "如果检索片段无法支持结论，需要明确说明文档信息不足。"
                    "回答中应尽量指出依据来自哪个标题或片段，避免编造不存在的规则和数字。"
                ),
            },
            {
                "title": "文档纠错规范",
                "content": (
                    "文档纠错需要识别错别字、语病、重复表达、语义不清、格式不一致和口语化表达。"
                    "修改建议应保留原文含义，不应改变业务结论。"
                    "对于制度或合同类文本，应避免擅自改写法律含义。"
                ),
            },
            {
                "title": "待办事项抽取规范",
                "content": (
                    "从会议纪要和项目文档中抽取待办事项时，应识别动作、负责人、截止时间和依赖条件。"
                    "如果负责人或时间缺失，应在结果中标记为未明确。"
                    "待办事项应转换为可执行描述，例如“完成接口联调”而不是“接口问题”。"
                ),
            },
            {
                "title": "文档风险扫描规范",
                "content": (
                    "文档风险扫描适用于制度、流程、项目计划和合同草案。"
                    "常见风险包括责任边界不清、截止时间缺失、验收标准不明确、数据口径不一致和异常处理缺失。"
                    "风险结论应给出依据和建议处理方式。"
                ),
            },
        ]
        self.add_documents(default_docs)
        logger.info(f"已导入默认知识库: {len(default_docs)} 篇文档")

    @staticmethod
    def _clean_metadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
        cleaned: Dict[str, Any] = {}
        for key, value in metadata.items():
            if value is None:
                cleaned[key] = ""
            elif isinstance(value, (str, int, float, bool)):
                cleaned[key] = value
            else:
                cleaned[key] = str(value)
        return cleaned

    @classmethod
    def _metadata_with_defaults(cls, metadata: Dict[str, Any]) -> Dict[str, Any]:
        meta = dict(metadata or {})
        created_at = str(meta.get("created_at") or "")
        meta.setdefault("doc_id", "")
        meta.setdefault("title", "")
        meta.setdefault("file_type", "knowledge")
        meta.setdefault("created_at", created_at)
        meta.setdefault("doc_date", created_at or "unknown")
        meta.setdefault("version", "unknown")
        meta.setdefault("status", "unknown")
        meta.setdefault("source_authority", "unknown")
        meta.setdefault("source_type", "knowledge_chunk")
        return cls._clean_metadata(meta)
