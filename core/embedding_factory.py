"""
Embedding 模型工厂 — 支持中文优化 Embedding 模型切换（R-RAG03）。

提供统一的 Embedding Function 创建接口，支持：
- bge-large-zh-v1.5: BAAI 中文优化模型（推荐）
- text2vec-large-chinese: 备选中文模型
- all-MiniLM-L6-v2: ChromaDB 默认（英文优化，向后兼容）

用法:
    from core.embedding_factory import create_embedding_function
    ef = create_embedding_function("bge-large-zh-v1.5")
    collection = client.get_or_create_collection(..., embedding_function=ef)
"""
from __future__ import annotations

import logging
import os
import hashlib
from typing import Any, Optional

logger = logging.getLogger(__name__)

# 中文 Embedding 模型配置
EMBEDDING_MODELS = {
    "bge-large-zh-v1.5": {
        "name": "BAAI/bge-large-zh-v1.5",
        "description": "BGE 中文大模型，1024维，C-MTEB 中文评测榜首",
        "dimension": 1024,
        "max_seq_length": 512,
    },
    "bge-base-zh-v1.5": {
        "name": "BAAI/bge-base-zh-v1.5",
        "description": "BGE 中文基础模型，768维，速度更快",
        "dimension": 768,
        "max_seq_length": 512,
    },
    "text2vec-large-chinese": {
        "name": "shibing624/text2vec-large-chinese",
        "description": "CoSENT 训练的中文句向量模型，1024维",
        "dimension": 1024,
        "max_seq_length": 256,
    },
    "all-MiniLM-L6-v2": {
        "name": "all-MiniLM-L6-v2",
        "description": "ChromaDB 默认英文模型，384维",
        "dimension": 384,
        "max_seq_length": 256,
    },
}


class HashEmbeddingFunction:
    """Small deterministic fallback embedding function for local tests/dev."""

    def __init__(self, dimension: int = 384):
        self.dimension = dimension

    def __call__(self, input: Any) -> list:
        vectors = []
        for text in input:
            raw = str(text or "").encode("utf-8", errors="ignore")
            digest = hashlib.sha256(raw).digest()
            values = []
            while len(values) < self.dimension:
                for byte in digest:
                    values.append((byte / 127.5) - 1.0)
                    if len(values) >= self.dimension:
                        break
                digest = hashlib.sha256(digest).digest()
            try:
                import numpy as np

                vectors.append(np.asarray(values, dtype=np.float32))
            except ImportError:
                vectors.append(values)
        return vectors

    @staticmethod
    def name() -> str:
        return "videobrief-hash-embedding"


def _fallback_embedding_function(reason: str = "") -> HashEmbeddingFunction:
    if reason:
        logger.warning("Embedding: 使用本地 HashEmbeddingFunction 兜底: %s", reason)
    return HashEmbeddingFunction(dimension=384)


def create_embedding_function(
    model_key: Optional[str] = None,
    device: str = "cpu",
) -> Optional[Any]:
    """创建 ChromaDB 兼容的 Embedding Function。

    Args:
        model_key: EMBEDDING_MODELS 中的键名（默认从 EMBEDDING_MODEL 环境变量读取）
        device: 推理设备（cpu / cuda）

    Returns:
        ChromaDB embedding function；始终返回有效 EF（不再返回 None），
        确保 PersistentClient 模式也能正常索引文档。
    """
    if model_key is None:
        model_key = os.getenv("EMBEDDING_MODEL", "")

    if str(model_key).strip().lower() in {"hash", "deterministic", "test"}:
        logger.info("Embedding: 使用显式 HashEmbeddingFunction")
        return HashEmbeddingFunction(dimension=384)

    # ── 默认模型：显式创建 ONNX all-MiniLM-L6-v2 ─────────────────────────
    if not model_key or model_key == "default":
        try:
            from chromadb.utils import embedding_functions
            ef = embedding_functions.DefaultEmbeddingFunction()
            # 热身：验证模型可用
            _ = ef(["test"])
            logger.info("Embedding: 使用 ChromaDB 默认 ONNX 模型（all-MiniLM-L6-v2）")
            return ef
        except ImportError:
            logger.warning("chromadb.utils.embedding_functions 不可用，无法创建默认 EF")
            return _fallback_embedding_function("chromadb embedding_functions unavailable")
        except Exception as e:
            logger.warning(f"Embedding: 默认 ONNX 模型加载失败: {e}")
            return _fallback_embedding_function(str(e))

    model_info = EMBEDDING_MODELS.get(model_key)
    if model_info is None:
        logger.warning(f"Embedding: 未知模型 '{model_key}'，回退到默认 ONNX 模型")
        try:
            from chromadb.utils import embedding_functions
            ef = embedding_functions.DefaultEmbeddingFunction()
            _ = ef(["test"])
            logger.info("Embedding: 回退到 ChromaDB 默认 ONNX 模型（all-MiniLM-L6-v2）")
            return ef
        except Exception:
            return _fallback_embedding_function("unknown model fallback unavailable")

    try:
        from chromadb.utils import embedding_functions
    except ImportError:
        logger.warning("chromadb.utils.embedding_functions 不可用，回退到默认 ONNX 模型")
        return _fallback_embedding_function("chromadb embedding_functions unavailable")

    try:
        ef = embedding_functions.SentenceTransformerEmbeddingFunction(
            model_name=model_info["name"],
            device=device,
        )
        # 热身：加载模型到内存
        _ = ef(["测试"])
        logger.info(
            f"Embedding: 已加载 {model_info['description']} "
            f"({model_info['name']}, dim={model_info['dimension']}, device={device})"
        )
        return ef
    except Exception as e:
        logger.warning(f"Embedding: 加载 {model_info['name']} 失败: {e}，回退到默认 ONNX 模型")
        try:
            from chromadb.utils import embedding_functions
            ef = embedding_functions.DefaultEmbeddingFunction()
            _ = ef(["test"])
            logger.info("Embedding: 回退到 ChromaDB 默认 ONNX 模型（all-MiniLM-L6-v2）")
            return ef
        except Exception:
            return _fallback_embedding_function(str(e))


def get_embedding_dimension(model_key: Optional[str] = None) -> int:
    """获取指定模型的向量维度（用于索引重建判断）。"""
    if model_key is None:
        model_key = os.getenv("EMBEDDING_MODEL", "")
    model_info = EMBEDDING_MODELS.get(model_key)
    return model_info["dimension"] if model_info else 384


def supports_chinese(model_key: Optional[str] = None) -> bool:
    """判断当前模型是否支持中文优化。"""
    if model_key is None:
        model_key = os.getenv("EMBEDDING_MODEL", "")
    return model_key not in ("", "default", "all-MiniLM-L6-v2")
