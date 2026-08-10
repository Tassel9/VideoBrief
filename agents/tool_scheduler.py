# agents/tool_scheduler.py — 工具调用调度器
"""
R-TCO01/02/03/04/05: 工具调用调度器 —— 依赖分析 → 策略排序 → 生成执行计划。

五阶段调度管道：
  Stage 1: partition_tool_calls(tool_calls) — 按并发安全/不安全分批（保留现有逻辑）
  Stage 2: ToolDependencyGraph.build(tool_calls) — 分析 I/O 依赖，构建有向无环图
  Stage 3: topological_sort(dag) — Kahn 算法 → 分层执行计划
  Stage 4: 策略排序器（Risk → Cost → Reliability → WriteAfterRead）
  Stage 5: 生成 ExecutionPlan

设计原则：
  - 不改变 LLM 的工具选择权，只优化执行顺序
  - 系统排序优先生效，LLM 顺序作为 tie-breaker
  - 排序失败时降级到原始 partition_tool_calls 逻辑
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple

from agents.base import CONCURRENCY_SAFE_TOOLS, partition_tool_calls
from agents.permission import DOCUMENT_WRITE_TOOLS
from agents.tool_dependency import DependencyGraph, ToolCallNode, ToolDependencyGraph

logger = logging.getLogger(__name__)


# ── 写入工具集合（R-TCO02: "先读后写"强制执行）─────────────────────────────

# 纳入 DOCUMENT_WRITE_TOOLS + 已知的 Agent 写入工具
_WRITE_TOOL_NAMES: Set[str] = set(DOCUMENT_WRITE_TOOLS) | {
    "write_document", "edit_document", "export_document",
    "create_skill",
}


def _is_write_tool(tool_name: str) -> bool:
    """判断工具是否为写入操作。"""
    return tool_name in _WRITE_TOOL_NAMES


# ── 枚举定义 ─────────────────────────────────────────────────────────────────

class LayerType(Enum):
    """执行层类型"""
    READ_ONLY = "read_only"         # 全只读工具，可安全并行
    MIXED = "mixed"                  # 混合（不应出现，已有 WriteAfterRead 保证分离）
    WRITE_BARRIER = "write_barrier"  # 含写入操作，需等待前层完成后串行执行


class GuardAction(Enum):
    """可靠性守卫动作（R-TCO05）"""
    PROCEED = "proceed"     # 正常执行
    PRECHECK = "precheck"   # 先预检查再执行
    DEGRADE = "degrade"     # 降级到 fallback 工具


# ── 数据结构 ─────────────────────────────────────────────────────────────────

@dataclass
class SchedulingContext:
    """调度上下文（传递请求级信息，不参与排序决策）"""
    request_id: str = ""
    user_id: str = ""
    conv_id: str = ""
    available_tools: Optional[List[Dict[str, Any]]] = None
    cost_tracker: Any = None
    reliability_tracker: Any = None


@dataclass
class SchedulingMetadata:
    """排序元数据（写入 trace）"""
    original_order: List[str] = field(default_factory=list)
    reordered_order: List[str] = field(default_factory=list)
    reorder_reasons: List[str] = field(default_factory=list)
    skip_reasons: List[str] = field(default_factory=list)
    dependency_edges: List[Tuple[str, str]] = field(default_factory=list)
    risk_reorders: int = 0
    cost_reorders: int = 0
    low_cost_mode: bool = False


@dataclass
class ExecutionLayer:
    """单层执行单元"""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    has_write_barrier: bool = False
    layer_type: LayerType = LayerType.READ_ONLY


@dataclass
class ExecutionPlan:
    """分层执行计划"""
    layers: List[ExecutionLayer] = field(default_factory=list)
    metadata: SchedulingMetadata = field(default_factory=SchedulingMetadata)

    @property
    def total_layers(self) -> int:
        return len(self.layers)


# ── 策略排序器 ───────────────────────────────────────────────────────────────

class RiskOrderingStrategy:
    """R-TCO03: 同层工具按风险升序排列（low → medium → high → critical）"""

    RISK_WEIGHTS = {
        "low": 0,
        "medium": 1,
        "high": 2,
        "critical": 3,
    }

    def apply(self, layer: ExecutionLayer) -> ExecutionLayer:
        layer.tool_calls.sort(
            key=lambda tc: self.RISK_WEIGHTS.get(
                tc.get("_risk_level", "low"), 0
            )
        )
        return layer

    def should_skip_high_risk(
        self, layer_results: Dict[str, Any], next_layer: ExecutionLayer
    ) -> bool:
        """如果低风险工具失败，是否跳过后续高风险工具。"""
        has_error = any(
            isinstance(r, dict) and not r.get("success", True)
            for r in layer_results.values()
        ) or any(
            hasattr(r, 'success') and not r.success
            for r in layer_results.values()
        )
        if has_error:
            high_risk = any(
                tc.get("_risk_level", "low") in ("high", "critical")
                for tc in next_layer.tool_calls
            )
            if high_risk:
                return True
        return False


class CostOrderingStrategy:
    """R-TCO04: 同层工具按成本升序排列（便宜的先执行）"""

    def apply(self, layer: ExecutionLayer) -> ExecutionLayer:
        layer.tool_calls.sort(key=lambda tc: (
            (tc.get("_cost_estimate") or {}).get("api_call_cost", 0) if tc.get("_cost_estimate") else 0,
            (tc.get("_cost_estimate") or {}).get("avg_latency_ms", 0) if tc.get("_cost_estimate") else 0,
        ))
        return layer


class WriteAfterReadStrategy:
    """R-TCO02: 写入工具绝对后置——确保所有读取/校验先于写入执行。"""

    def apply_to_layers(self, layers: List[ExecutionLayer]) -> List[ExecutionLayer]:
        """将包含写入工具的 layer 重排到所有纯只读 layer 之后。"""
        read_layers = []
        write_layers = []
        for layer in layers:
            has_write = any(
                _is_write_tool(tc.get("name", ""))
                for tc in layer.tool_calls
            )
            if has_write:
                layer.has_write_barrier = True
                layer.layer_type = LayerType.WRITE_BARRIER
                write_layers.append(layer)
            else:
                layer.layer_type = LayerType.READ_ONLY
                read_layers.append(layer)

        if write_layers:
            logger.debug(
                "tool_scheduler.write_after_read read_layers=%d write_layers=%d",
                len(read_layers), len(write_layers),
            )

        return read_layers + write_layers


# ── 主编排器 ─────────────────────────────────────────────────────────────────

class ToolCallScheduler:
    """工具调用调度器：依赖分析 → 策略排序 → 生成执行计划。

    使用方式：
        scheduler = ToolCallScheduler(write_after_read=True)
        plan = scheduler.schedule(tool_calls, context=SchedulingContext(...))

        for layer in plan.layers:
            if layer.layer_type == LayerType.READ_ONLY:
                results = await asyncio.gather(*[execute(tc) for tc in layer.tool_calls])
            else:
                results = [await execute(tc) for tc in layer.tool_calls]
    """

    def __init__(
        self,
        scheduling_enabled: bool = True,
        risk_ordering: bool = True,
        cost_ordering: bool = True,
        reliability_weighting: bool = False,  # Phase 3 (R-TCO05)
        write_after_read: bool = True,
        allow_write_before_read: bool = False,
    ):
        self.scheduling_enabled = scheduling_enabled
        self.risk_ordering = risk_ordering
        self.cost_ordering = cost_ordering
        self.reliability_weighting = reliability_weighting
        self.write_after_read = write_after_read
        self.allow_write_before_read = allow_write_before_read

        self._dep_graph = ToolDependencyGraph()

    # ── 主编排入口 ──────────────────────────────────────────────────────

    def schedule(
        self,
        tool_calls: list,
        context: Optional[SchedulingContext] = None,
        *,
        tool_registry: Any = None,
    ) -> ExecutionPlan:
        """主编排入口。

        Args:
            tool_calls: LLM 输出的工具调用列表
            context: 调度上下文
            tool_registry: 工具注册表（用于获取 I/O schema、depends_on 等）

        Returns:
            ExecutionPlan — 分层执行计划
        """
        ctx = context or SchedulingContext()

        # 空输入或 None → 空计划
        if not tool_calls:
            return ExecutionPlan(metadata=SchedulingMetadata(
                original_order=[],
                reorder_reasons=["empty_input"],
            ))

        metadata = SchedulingMetadata(
            original_order=[tc.get("id", "") for tc in tool_calls],
        )

        # 调度关闭或空列表 → 退回原始逻辑
        if not self.scheduling_enabled or not tool_calls:
            return self._fallback_plan(tool_calls, metadata)

        # 注入工具元数据到 tool_calls（risk_level, cost_estimate）
        if tool_registry is not None:
            self._annotate_tool_calls(tool_calls, tool_registry)

        try:
            # Stage 1: 按并发安全分批（保留现有逻辑）
            batches = partition_tool_calls(tool_calls)

            # Stage 2: 构建依赖 DAG
            dag = self._dep_graph.build(tool_calls, tool_registry=tool_registry)

            # 循环依赖检测
            if self._dep_graph.has_cycle(dag):
                logger.error("tool_scheduler.cycle_detected rejecting execution")
                metadata.reorder_reasons.append("cycle_detected_rejected")
                return self._fallback_plan(tool_calls, metadata)

            metadata.dependency_edges = list(dag.edges)

            # Stage 3: 拓扑排序
            sorted_layers = self._dep_graph.topological_sort(dag)

            if not sorted_layers:
                return self._fallback_plan(tool_calls, metadata)

            # 构建 ExecutionLayer 列表
            layers = self._build_layers(sorted_layers, tool_calls, dag)

            # Stage 4: 策略排序器
            layers = self._apply_ordering_strategies(layers, metadata)

            # Stage 5: 生成执行计划
            metadata.reordered_order = [
                tc.get("id", "")
                for layer in layers
                for tc in layer.tool_calls
            ]

            return ExecutionPlan(layers=layers, metadata=metadata)

        except Exception as exc:
            logger.warning(
                "tool_scheduler.fallback reason=%s",
                exc,
                exc_info=True,
            )
            metadata.reorder_reasons.append(f"scheduler_error: {exc}")
            return self._fallback_plan(tool_calls, metadata)

    # ── 降级：退回原始 partition_tool_calls 逻辑 ──────────────────────────

    def _fallback_plan(
        self,
        tool_calls: list,
        metadata: SchedulingMetadata,
    ) -> ExecutionPlan:
        """降级到原始 partition_tool_calls 的简单分批。"""
        batches = partition_tool_calls(tool_calls)
        layers = []
        for batch in batches:
            has_write = any(
                _is_write_tool(tc.get("name", "")) for tc in batch
            )
            layers.append(ExecutionLayer(
                tool_calls=batch,
                has_write_barrier=has_write,
                layer_type=LayerType.WRITE_BARRIER if has_write else LayerType.READ_ONLY,
            ))

        if self.write_after_read and not self.allow_write_before_read:
            write_strategy = WriteAfterReadStrategy()
            layers = write_strategy.apply_to_layers(layers)

        metadata.reordered_order = [
            tc.get("id", "") for layer in layers for tc in layer.tool_calls
        ]
        return ExecutionPlan(layers=layers, metadata=metadata)

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _annotate_tool_calls(self, tool_calls: list, tool_registry: Any) -> None:
        """为每个 tool_call 注入工具元数据（risk_level, cost_estimate）。"""
        for tc in tool_calls:
            tool_name = tc.get("name", "")
            try:
                if hasattr(tool_registry, 'get_tool'):
                    tool = tool_registry.get_tool(tool_name)
                elif hasattr(tool_registry, 'get'):
                    tool = tool_registry.get(tool_name)
                else:
                    continue

                if tool is None:
                    continue

                # risk_level
                if hasattr(tool, 'manifest') and tool.manifest:
                    tc["_risk_level"] = getattr(tool.manifest, 'risk_level', 'low')
                elif hasattr(tool, 'risk_level'):
                    tc["_risk_level"] = tool.risk_level

                # cost_estimate
                if hasattr(tool, 'cost_estimate'):
                    ce = tool.cost_estimate
                    tc["_cost_estimate"] = {
                        "avg_tokens": getattr(ce, 'avg_tokens', 0),
                        "api_call_cost": getattr(ce, 'api_call_cost', 0.0),
                        "avg_latency_ms": getattr(ce, 'avg_latency_ms', 0),
                        "is_expensive": getattr(ce, 'is_expensive', False),
                    }
            except Exception:
                pass

    def _build_layers(
        self,
        sorted_layers: List[List[str]],
        tool_calls: list,
        dag: DependencyGraph,
    ) -> List[ExecutionLayer]:
        """将拓扑排序后的 call_id 列表转换为 ExecutionLayer 列表。"""
        # 建立 call_id → tool_call 映射
        tc_map: Dict[str, Dict[str, Any]] = {
            tc.get("id", ""): tc for tc in tool_calls
        }

        layers: List[ExecutionLayer] = []
        for call_ids in sorted_layers:
            tcs = [tc_map[cid] for cid in call_ids if cid in tc_map]
            if not tcs:
                continue
            has_write = any(_is_write_tool(tc.get("name", "")) for tc in tcs)
            layers.append(ExecutionLayer(
                tool_calls=tcs,
                has_write_barrier=has_write,
                layer_type=LayerType.WRITE_BARRIER if has_write else LayerType.READ_ONLY,
            ))
        return layers

    def _apply_ordering_strategies(
        self,
        layers: List[ExecutionLayer],
        metadata: SchedulingMetadata,
    ) -> List[ExecutionLayer]:
        """按优先级依次应用排序策略：Risk → Cost → Reliability → WriteAfterRead。"""

        # R-TCO03: 风险排序（同层内按风险升序）
        if self.risk_ordering:
            risk_strategy = RiskOrderingStrategy()
            for layer in layers:
                risk_strategy.apply(layer)

        # R-TCO04: 成本排序（同层内按成本升序）
        if self.cost_ordering:
            cost_strategy = CostOrderingStrategy()
            for layer in layers:
                cost_strategy.apply(layer)

        # R-TCO05: 可靠性加权（Phase 3，默认关闭）
        if self.reliability_weighting:
            # 预留接口：未来接入 ToolReliabilityTracker
            pass

        # R-TCO02: 写入工具绝对后置
        if self.write_after_read and not self.allow_write_before_read:
            write_strategy = WriteAfterReadStrategy()
            original_layer_count = len(layers)
            layers = write_strategy.apply_to_layers(layers)
            if len(layers) != original_layer_count:
                metadata.reorder_reasons.append("write_after_read")
                metadata.risk_reorders += 1

        return layers
