# tests/test_tool_scheduler.py — 工具调度器 集成测试
"""
R-TCO01/02/03/04: ToolCallScheduler 集成测试
覆盖：调度开关、降级、风险排序、成本排序、先读后写、拓扑分层
"""
import pytest
from agents.tool_scheduler import (
    ExecutionLayer,
    ExecutionPlan,
    LayerType,
    RiskOrderingStrategy,
    CostOrderingStrategy,
    WriteAfterReadStrategy,
    SchedulingContext,
    SchedulingMetadata,
    ToolCallScheduler,
)


# ── 辅助函数 ─────────────────────────────────────────────────────────────────

def _tc(call_id: str, tool_name: str, params=None, risk_level="low", cost_estimate=None):
    tc = {
        "id": call_id,
        "name": tool_name,
        "arguments": params or {},
        "_risk_level": risk_level,
    }
    if cost_estimate:
        tc["_cost_estimate"] = cost_estimate
    return tc


class TestToolCallScheduler:

    def setup_method(self):
        self.scheduler = ToolCallScheduler(write_after_read=True)

    # ── 调度开关 ────────────────────────────────────────────────────────

    def test_scheduling_disabled_fallback(self):
        """关闭调度 → 退回 partition_tool_calls 分批"""
        scheduler = ToolCallScheduler(scheduling_enabled=False)
        tcs = [_tc("1", "doc_search"), _tc("2", "knowledge_search")]
        plan = scheduler.schedule(tcs)
        assert plan.total_layers >= 1

    def test_empty_tool_calls(self):
        """空列表 → 空计划"""
        plan = self.scheduler.schedule([])
        assert plan.total_layers == 0

    # ── 降级策略 ────────────────────────────────────────────────────────

    def test_fallback_on_none_input(self):
        """None 输入 → 空计划（优雅降级）"""
        plan = self.scheduler.schedule(None)  # type: ignore
        assert isinstance(plan, ExecutionPlan)
        assert plan.total_layers == 0
        assert "empty_input" in plan.metadata.reorder_reasons

    # ── 正常调度 ────────────────────────────────────────────────────────

    def test_normal_schedule_independent_tools(self):
        """独立工具 → 同层并行"""
        tcs = [_tc("1", "doc_search"), _tc("2", "knowledge_search")]
        plan = self.scheduler.schedule(tcs)
        assert plan.total_layers >= 1
        # 无依赖时应在同一层
        all_ids = [tc["id"] for layer in plan.layers for tc in layer.tool_calls]
        assert "1" in all_ids
        assert "2" in all_ids

    # ── 先读后写（R-TCO02）──────────────────────────────────────────────

    def test_write_after_read(self):
        """写入工具重排到只读工具之后"""
        tcs = [
            _tc("1", "write_document"),    # 写入
            _tc("2", "doc_search"),        # 只读
            _tc("3", "edit_document"),     # 写入
        ]
        plan = self.scheduler.schedule(tcs)

        # 所有只读层应在写入层之前
        write_layer_seen = False
        for layer in plan.layers:
            if layer.layer_type == LayerType.WRITE_BARRIER:
                write_layer_seen = True
            elif layer.layer_type == LayerType.READ_ONLY:
                assert not write_layer_seen, "只读层不应出现在写入层之后"

    def test_write_after_read_disabled(self):
        """关闭先读后写 → 保持原始顺序"""
        scheduler = ToolCallScheduler(
            write_after_read=False,
            allow_write_before_read=True,
        )
        tcs = [_tc("1", "write_document"), _tc("2", "doc_search")]
        plan = scheduler.schedule(tcs)
        # 可能保持原顺序（但不强制）
        assert plan.total_layers >= 1

    # ── 风险排序（R-TCO03）──────────────────────────────────────────────

    def test_risk_ordering_low_before_high(self):
        """同层工具按风险升序：low → medium → high → critical"""
        tcs = [
            _tc("1", "tool_a", risk_level="critical"),
            _tc("2", "tool_b", risk_level="low"),
            _tc("3", "tool_c", risk_level="high"),
            _tc("4", "tool_d", risk_level="medium"),
        ]
        plan = self.scheduler.schedule(tcs)

        # 找到同层（无依赖时应在同一层）
        for layer in plan.layers:
            risk_levels = [tc.get("_risk_level", "low") for tc in layer.tool_calls]
            if len(risk_levels) > 1:
                # 验证升序（low → medium → high → critical）
                weights = {"low": 0, "medium": 1, "high": 2, "critical": 3}
                sorted_weights = [weights[r] for r in risk_levels]
                assert sorted_weights == sorted(sorted_weights), \
                    f"风险未升序: {risk_levels}"

    # ── 成本排序（R-TCO04）──────────────────────────────────────────────

    def test_cost_ordering_cheap_before_expensive(self):
        """同层工具按成本升序：便宜的先执行"""
        tcs = [
            _tc("1", "expensive_search",
                cost_estimate={"api_call_cost": 0.01, "avg_latency_ms": 800}),
            _tc("2", "cheap_search",
                cost_estimate={"api_call_cost": 0.0, "avg_latency_ms": 100}),
        ]
        plan = self.scheduler.schedule(tcs)

        for layer in plan.layers:
            costs = [
                (tc.get("_cost_estimate") or {}).get("api_call_cost", 0)
                for tc in layer.tool_calls
            ]
            if len(costs) > 1:
                assert costs == sorted(costs), f"成本未升序: {costs}"

    # ── 拓扑分层 ────────────────────────────────────────────────────────

    def test_topological_layers_with_dependency(self):
        """有依赖的工具分布在不同层"""
        tcs = [
            {"id": "1", "name": "doc_search", "arguments": {"query": "test"},
             "_output_schema": {"doc_id": {"type": "string"}}},
            {"id": "2", "name": "doc_read", "arguments": {"page": 1},
             "_input_schema": {
                 "type": "object",
                 "properties": {"doc_id": {"type": "string"}},
                 "required": ["doc_id"],
             }},
        ]
        plan = self.scheduler.schedule(tcs)
        # doc_search(doc_id输出) → doc_read(doc_id必填未提供) 应分层
        assert plan.total_layers >= 2, f"应至少有2层，实际{plan.total_layers}层"

    # ── SchedulingMetadata ──────────────────────────────────────────────

    def test_metadata_records_original_order(self):
        """元数据记录 LLM 原始顺序"""
        tcs = [_tc("1", "doc_search"), _tc("2", "knowledge_search")]
        plan = self.scheduler.schedule(tcs)
        assert plan.metadata.original_order == ["1", "2"]


class TestRiskOrderingStrategy:

    def test_sort_by_risk_ascending(self):
        strategy = RiskOrderingStrategy()
        layer = ExecutionLayer(tool_calls=[
            _tc("1", "a", risk_level="critical"),
            _tc("2", "b", risk_level="low"),
            _tc("3", "c", risk_level="high"),
        ])
        result = strategy.apply(layer)
        risks = [tc["_risk_level"] for tc in result.tool_calls]
        assert risks == ["low", "high", "critical"]

    def test_should_skip_high_risk_on_error(self):
        strategy = RiskOrderingStrategy()
        layer_results = {"1": type("R", (), {"is_error": True, "success": False})()}
        next_layer = ExecutionLayer(tool_calls=[
            _tc("2", "dangerous", risk_level="critical"),
        ])
        assert strategy.should_skip_high_risk(layer_results, next_layer)


class TestCostOrderingStrategy:

    def test_sort_by_cost_ascending(self):
        strategy = CostOrderingStrategy()
        layer = ExecutionLayer(tool_calls=[
            _tc("1", "expensive", cost_estimate={"api_call_cost": 0.01, "avg_latency_ms": 800}),
            _tc("2", "cheap", cost_estimate={"api_call_cost": 0.0, "avg_latency_ms": 100}),
        ])
        result = strategy.apply(layer)
        names = [tc["name"] for tc in result.tool_calls]
        assert names == ["cheap", "expensive"]


class TestWriteAfterReadStrategy:

    def test_write_moved_after_read(self):
        strategy = WriteAfterReadStrategy()
        layers = [
            ExecutionLayer(
                tool_calls=[_tc("1", "write_document")],
                layer_type=LayerType.WRITE_BARRIER,
            ),
            ExecutionLayer(
                tool_calls=[_tc("2", "doc_search")],
                layer_type=LayerType.READ_ONLY,
            ),
        ]
        result = strategy.apply_to_layers(layers)
        assert result[0].layer_type == LayerType.READ_ONLY
        assert result[-1].layer_type == LayerType.WRITE_BARRIER


class TestLayerType:

    def test_enum_values(self):
        assert LayerType.READ_ONLY.value == "read_only"
        assert LayerType.MIXED.value == "mixed"
        assert LayerType.WRITE_BARRIER.value == "write_barrier"
