"""Tests for hybrid structured+unstructured retrieval (R-HSR01~08)."""

import pytest


# ── R-HSR01: data_source routing ──────────────────────────────────────────────

class TestDataSourceRouting:
    """跨模查询路由 — structured_only / unstructured_only / hybrid 三路分类."""

    @pytest.fixture
    def router(self):
        from mcp.tool_router import ToolRouter
        return ToolRouter()

    def test_route_aggregation_without_analysis_to_structured(self, router):
        """聚合查询无分析词 → structured_only."""
        route = router.route_data_source("列出上个月销售额最高的 10 个产品")
        assert route.mode == "structured_only"

    def test_route_comparison_without_analysis_to_structured(self, router):
        """对比查询无分析词 → structured_only."""
        route = router.route_data_source("Q3 同比去年变化了多少")
        assert route.mode == "structured_only"

    def test_route_pure_knowledge_to_unstructured(self, router):
        """纯知识查询 → unstructured_only."""
        route = router.route_data_source("公司的休假政策是什么")
        assert route.mode == "unstructured_only"

    def test_route_hybrid_data_and_analysis(self, router):
        """数据词 + 分析词 → hybrid."""
        route = router.route_data_source("Q3 销售额下降的原因是什么")
        assert route.mode == "hybrid"

    def test_route_single_data_keyword_to_unstructured(self, router):
        """仅有数据词无分析词无聚合/对比 → unstructured_only."""
        route = router.route_data_source("销售额")
        assert route.mode == "unstructured_only"

    def test_route_empty_message_to_unstructured(self, router):
        """空消息 → unstructured_only."""
        route = router.route_data_source("")
        assert route.mode == "unstructured_only"

    def test_route_rules_hit_populated(self, router):
        """rules_hit 应包含路由依据."""
        route = router.route_data_source("Top 10 销售额下降的原因是什么")
        assert len(route.rules_hit) > 0
        assert "data_source:hybrid" in route.rules_hit

    @pytest.mark.parametrize(
        "question",
        [
            "How many rows are in the sheet?",
            "Which region has the highest revenue?",
            "What is the correlation between sales and cost?",
            "Is the hidden sheet protected?",
            "Explain the formula in B12",
        ],
    )
    def test_english_ocb_queries_route_to_structured(self, router, question):
        assert router.route_data_source(question).mode == "structured_only"

    def test_route_confidence_in_range(self, router):
        """confidence 应在 0~1 之间."""
        for msg in ("排名", "原因是什么 销售额下降了", "休假政策"):
            route = router.route_data_source(msg)
            assert 0.0 <= route.confidence <= 1.0


# ── R-HSR04: fusion prompt ────────────────────────────────────────────────────

class TestHybridFusionPrompt:
    """混合结果融合 prompt 构建."""

    def test_fusion_prompt_with_both_available(self):
        """两路都有结果时 prompt 包含数据+文档两部分."""
        from mcp.data_source_router import HybridFusionContext, SQLResult
        from mcp.hybrid_fusion import build_hybrid_fusion_prompt

        ctx = HybridFusionContext(
            sql_result=SQLResult(
                columns=[{"name": "product", "type": "TEXT"}, {"name": "sales", "type": "REAL"}],
                rows=[["产品A", 1000.0], ["产品B", 800.0]],
                row_count=2,
                sql="SELECT product_name, SUM(sales) FROM t GROUP BY product_name",
                source="sales_db",
            ),
            rag_chunks=[
                {"title": "Q3报告", "content": "销售额下降主要是因为市场需求减少"},
            ],
        )
        prompt = build_hybrid_fusion_prompt(ctx)
        assert "结构化数据" in prompt
        assert "产品A" in prompt
        assert "文档检索结果" in prompt
        assert "Q3报告" in prompt
        assert "数据溯源" in prompt
        assert "文档溯源" in prompt

    def test_fusion_prompt_sql_error_only(self):
        """SQL 失败时 prompt 只含错误信息."""
        from mcp.data_source_router import HybridFusionContext
        from mcp.hybrid_fusion import build_hybrid_fusion_prompt

        ctx = HybridFusionContext(sql_error="数据库连接超时")
        prompt = build_hybrid_fusion_prompt(ctx)
        assert "数据库查询未成功" in prompt
        assert "数据库连接超时" in prompt

    def test_fusion_prompt_rag_error_only(self):
        """RAG 失败时 prompt 只含错误信息."""
        from mcp.data_source_router import HybridFusionContext
        from mcp.hybrid_fusion import build_hybrid_fusion_prompt

        ctx = HybridFusionContext(rag_error="检索服务不可用")
        prompt = build_hybrid_fusion_prompt(ctx)
        assert "文档检索未找到相关内容" in prompt
        assert "检索服务不可用" in prompt

    def test_fusion_prompt_empty_context(self):
        """空上下文不崩溃."""
        from mcp.data_source_router import HybridFusionContext
        from mcp.hybrid_fusion import build_hybrid_fusion_prompt

        ctx = HybridFusionContext()
        prompt = build_hybrid_fusion_prompt(ctx)
        assert "回答要求" in prompt  # 至少包含指令部分


# ── R-HSR06: SQL guard ────────────────────────────────────────────────────────

class TestSQLGuard:
    """SQL 安全校验."""

    @pytest.fixture
    def guard(self):
        from mcp.sql_guard import validate_sql_safety
        return validate_sql_safety

    def test_valid_select(self, guard):
        safe, reason = guard("SELECT * FROM users")
        assert safe
        assert reason == ""

    def test_valid_with(self, guard):
        safe, reason = guard("WITH cte AS (SELECT 1) SELECT * FROM cte")
        assert safe

    def test_block_insert(self, guard):
        safe, reason = guard("INSERT INTO users VALUES (1)")
        assert not safe
        # INSERT 不满足 SELECT 前缀 → prefix check 先拦截
        assert "SELECT" in reason or "INSERT" in reason

    def test_block_delete(self, guard):
        safe, reason = guard("DELETE FROM users WHERE id=1")
        assert not safe

    def test_block_drop(self, guard):
        safe, reason = guard("DROP TABLE users")
        assert not safe

    def test_block_semicolon_injection(self, guard):
        safe, reason = guard("SELECT * FROM users; DROP TABLE users")
        assert not safe

    def test_block_union_injection(self, guard):
        safe, reason = guard("SELECT * FROM users UNION SELECT * FROM passwords")
        assert not safe

    def test_block_sql_comment_injection(self, guard):
        safe, reason = guard("SELECT * FROM users -- DROP TABLE users")
        assert not safe

    def test_too_long_sql(self, guard):
        safe, reason = guard("SELECT " + "x" * 4000)
        assert not safe
        assert "4000" in reason

    def test_non_select_prefix(self, guard):
        safe, reason = guard("  EXPLAIN SELECT 1")
        assert safe  # EXPLAIN is allowed

    def test_explain_allowed(self, guard):
        safe, reason = guard("EXPLAIN SELECT * FROM users")
        assert safe


# ── R-HSR02: database_query contractual behavior ──────────────────────────────

class TestDatabaseQueryContract:
    """database_query 契约行为（不依赖真实 MCP Server）."""

    def test_empty_query_returns_error(self):
        """空查询返回错误."""
        from mcp.database_query import database_query_handler
        import asyncio
        result = asyncio.new_event_loop().run_until_complete(
            database_query_handler({"query": ""}, {})
        )
        assert result.error == "查询内容不能为空"
        assert result.row_count == 0

    def test_basic_sql_safety_blocks_dangerous(self):
        """Phase 1 安全检查阻止危险 SQL."""
        from mcp.database_query import _basic_sql_safety_check
        safe, reason = _basic_sql_safety_check("DROP TABLE users")
        assert not safe
        # DROP 不满足 SELECT 前缀 → prefix check 先拦截
        assert "SELECT" in reason or "DROP" in reason


# ── DataSourceRoute / SQLResult dataclasses ────────────────────────────────────

class TestDataContracts:
    """数据契约基本行为."""

    def test_data_source_route_defaults(self):
        from mcp.data_source_router import DataSourceRoute
        r = DataSourceRoute(mode="unknown", confidence=0.5)
        assert r.mode == "unknown"
        assert r.rules_hit == []

    def test_sql_result_optional_error(self):
        from mcp.data_source_router import SQLResult
        r = SQLResult(columns=[], rows=[], row_count=0)
        assert r.error is None
        assert r.truncated is False

    def test_hybrid_fusion_context_availability(self):
        from mcp.data_source_router import HybridFusionContext, SQLResult
        ctx = HybridFusionContext()
        assert not ctx.is_sql_available()
        assert not ctx.is_rag_available()
        assert not ctx.is_hybrid_available()

        ctx.sql_result = SQLResult(columns=[], rows=[], row_count=0, error="fail")
        assert not ctx.is_sql_available()  # error present

        ctx.sql_result = SQLResult(columns=[{"name":"x"}], rows=[[1]], row_count=1)
        assert ctx.is_sql_available()


@pytest.mark.asyncio
async def test_structured_result_is_passed_to_final_llm_messages():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agents.base import BaseAgent, Request
    from agents.types import AgentType
    from core.llm_client import LLMResponse, LLMTextBlock

    class FakeAgent(BaseAgent):
        agent_type = AgentType.GENERAL
        system_prompt = "test"

    class FakeToolManager:
        def get_function_definitions(self):
            return []

        async def call(self, name, params, **kwargs):
            assert name == "doc_table_query"
            assert kwargs["request"].tenant_id == "tenant-a"
            return SimpleNamespace(
                success=True,
                data={
                    "answerability": "sufficient",
                    "rows": [{"sheet_name": "Sales", "cell_range": "A2:B2", "values": {"needle": "present"}}],
                },
                error=None,
            )

    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock()))
    client.messages.create.return_value = LLMResponse(
        content=[LLMTextBlock(text="final")], raw={}, finish_reason="stop"
    )
    agent = FakeAgent(client=client, model="test")
    agent.inject_tool_manager(FakeToolManager())
    request = Request(
        message="What is in the highest row?",
        user_id="alice",
        tenant_id="tenant-a",
        conv_id="conv-a",
        doc_id="doc-a",
    )

    response = await agent._execute_structured_path(
        request, [{"role": "user", "content": request.message}]
    )

    sent_messages = client.messages.create.call_args.kwargs["messages"]
    assert response.content == "final"
    assert any("needle" in str(message.get("content")) for message in sent_messages)
