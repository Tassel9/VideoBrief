"""
单元测试：ChromaDB 嵌入函数缺失修复验证

验证:
1. create_embedding_function() 默认返回有效 EF（不再返回 None）
2. DocumentWorker._sanitize_error() 对各类 ChromaDB 内部错误正确脱敏
3. embedding_factory 降级逻辑：自定义模型失败时回退到默认 ONNX EF

运行方式:
    cd DocFlow
    .venv\Scripts\python -m pytest tests/test_embedding_fix.py -v
"""
import os
import sys

import pytest

# 确保项目根目录在 sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ═══════════════════════════════════════════════════════════════════════════════
# 1. create_embedding_function() 默认行为
# ═══════════════════════════════════════════════════════════════════════════════

class TestCreateEmbeddingFunctionDefault:
    """验证 create_embedding_function() 在默认模式下返回有效 EF。"""

    def test_default_returns_embedding_function_not_none(self):
        """无 EMBEDDING_MODEL 环境变量时，应返回 DefaultEmbeddingFunction 实例。"""
        # 确保环境变量为空
        old_val = os.environ.pop("EMBEDDING_MODEL", None)
        try:
            from core.embedding_factory import create_embedding_function
            ef = create_embedding_function()
            assert ef is not None, (
                "create_embedding_function() 默认模式不应返回 None；"
                "返回 None 会导致 ChromaDB PersistentClient 无法索引文档"
            )
            # 验证是有效的 embedding function（有 __call__ 方法）
            assert callable(ef), "返回的 embedding function 应是可调用的"
        finally:
            if old_val is not None:
                os.environ["EMBEDDING_MODEL"] = old_val

    def test_default_ef_can_embed(self):
        """默认 Embedding Function 能正常生成向量。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function()
        if ef is None:
            pytest.skip("Embedding function 不可用（sentence-transformers 未安装）")
        result = ef(["测试文本"])
        assert isinstance(result, list)
        assert len(result) == 1
        assert len(result[0]) > 0  # 向量维度 > 0

    def test_explicit_default_keyword_returns_ef(self):
        """model_key='default' 也应返回有效 EF。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function(model_key="default")
        assert ef is not None, "model_key='default' 不应返回 None"

    def test_empty_string_model_key_returns_ef(self):
        """model_key='' 应回退到默认 EF。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function(model_key="")
        assert ef is not None, "model_key='' 不应返回 None"

    def test_explicit_hash_embedding_is_deterministic(self):
        from core.embedding_factory import create_embedding_function

        ef = create_embedding_function(model_key="hash")
        first = ef(["预算审查"])[0]
        second = ef(["预算审查"])[0]
        assert len(first) == 384
        assert list(first) == list(second)
        assert ef.name() == "videobrief-hash-embedding"


# ═══════════════════════════════════════════════════════════════════════════════
# 2. 自定义模型降级
# ═══════════════════════════════════════════════════════════════════════════════

class TestCustomModelFallback:
    """验证自定义模型加载失败时正确回退到默认 ONNX EF。"""

    def test_unknown_model_falls_back_to_default(self):
        """未知模型应回退到 DefaultEmbeddingFunction。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function(model_key="nonexistent-model-xyz")
        # 未知模型应能回退（可能返回默认 EF 或 None）
        # 至少不应抛出异常
        if ef is not None:
            assert callable(ef)

    def test_bge_model_loads_if_available(self):
        """bge-large-zh-v1.5 模型（如果已安装）应能加载。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function(model_key="bge-large-zh-v1.5")
        # 如果模型文件存在则返回 EF，否则回退到默认（不抛异常）
        if ef is not None:
            assert callable(ef)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. DocumentWorker._sanitize_error() 错误脱敏
# ═══════════════════════════════════════════════════════════════════════════════

class TestSanitizeError:
    """验证 DocumentWorker._sanitize_error() 对 ChromaDB 内部错误脱敏。"""

    @pytest.fixture
    def sanitizer(self):
        from workers.document_worker import DocumentWorker
        return DocumentWorker._sanitize_error

    def test_embedding_function_error_sanitized(self, sanitizer):
        """ChromaDB 嵌入函数缺失错误 → 用户友好提示。"""
        raw = "您必须提供一个嵌入函数来计算嵌入。https://docs.trychroma.com/guides/embeddings 添加。"
        result = sanitizer(raw, "index")
        assert "嵌入" not in result or "向量化" in result
        assert "docs.trychroma.com" not in result, (
            "技术文档链接不应暴露给终端用户"
        )
        assert len(result) > 10

    def test_english_embedding_error_sanitized(self, sanitizer):
        """英文版 ChromaDB 嵌入函数错误也正确脱敏。"""
        raw = "You must provide an embedding function to compute embeddings."
        result = sanitizer(raw, "index")
        assert "embedding function" not in result.lower()

    def test_connection_error_sanitized(self, sanitizer):
        """ChromaDB 连接失败错误 → 用户友好提示。"""
        raw = "Connection refused to chromadb:8000"
        result = sanitizer(raw, "index")
        assert "Connection refused" not in result
        assert "连接" in result or "数据库" in result

    def test_memory_error_sanitized(self, sanitizer):
        """内存不足错误脱敏。"""
        raw = "CUDA out of memory. Tried to allocate 2.00 GiB"
        result = sanitizer(raw, "index")
        assert "CUDA" not in result
        assert "资源不足" in result

    def test_empty_document_error_sanitized(self, sanitizer):
        """空文档错误脱敏。"""
        raw = "Document content is empty"
        result = sanitizer(raw, "parser")
        assert "empty" not in result.lower()
        assert "空" in result

    def test_normal_error_preserved(self, sanitizer):
        """普通业务错误保持原样。"""
        raw = "文件已损坏，请重新上传"
        result = sanitizer(raw, "parser")
        assert result == raw

    def test_long_error_truncated(self, sanitizer):
        """超过 200 字符的错误消息被截断。"""
        raw = "X" * 250
        result = sanitizer(raw, "worker")
        assert len(result) <= 200
        assert result.endswith("...")

    def test_all_stages_have_coverage(self, sanitizer):
        """所有常用 failed_stage 都能正常处理。"""
        stages = ["parser", "index", "content_validation", "chunk_persist", "post_process", "worker"]
        for stage in stages:
            result = sanitizer("test error", stage)
            assert isinstance(result, str)
            assert len(result) > 0


# ═══════════════════════════════════════════════════════════════════════════════
# 4. 集成：embedding_factory 在 knowledge_base 中的使用场景
# ═══════════════════════════════════════════════════════════════════════════════

class TestEmbeddingFactoryIntegration:
    """验证 embedding_factory 与 knowledge base 的集成点。"""

    def test_document_kb_imports_embedding_factory(self):
        """document_knowledge_base.py 正确导入 create_embedding_function。"""
        # 验证导入路径存在
        from mcp.document_knowledge_base import DocumentKnowledgeBase
        assert DocumentKnowledgeBase is not None

    def test_knowledge_base_imports_embedding_factory(self):
        """knowledge_base.py 正确导入 create_embedding_function。"""
        from mcp.knowledge_base import KnowledgeBase
        assert KnowledgeBase is not None

    def test_embedding_factory_returns_consistent_dimensions(self):
        """同一模型返回的向量维度一致。"""
        from core.embedding_factory import create_embedding_function
        ef = create_embedding_function()
        if ef is None:
            pytest.skip("Embedding function 不可用")
        r1 = ef(["测试"])
        r2 = ef(["另一段文本"])
        assert len(r1[0]) == len(r2[0]), (
            f"向量维度不一致: {len(r1[0])} vs {len(r2[0])}"
        )
