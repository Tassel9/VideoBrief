# agents/tool_dependency.py — 工具调用依赖图与拓扑排序
"""
R-TCO01: 从 LLM 输出的 tool_calls 列表构建 I/O 依赖 DAG，
通过 Kahn 拓扑排序确定最优执行顺序（分层并行）。

数据依赖来源：
  1. 工具声明的 I/O schema 匹配（output_schema ↔ input_schema 字段重叠）
  2. LLM 在 tool_call 参数中显式引用前一工具的输出（如 "${prev.doc_id}"）
  3. 工具注册时声明的显式依赖（depends_on: [tool_name]）
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# 参数引用模式：${prev.field_name} 或 ${tool_name.field_name}
_PARAM_REF_PATTERN = re.compile(r'\$\{(\w+)\.(\w+)\}')


@dataclass
class ToolCallNode:
    """DAG 节点：一个工具调用"""
    call_id: str
    tool_name: str
    params: Dict[str, Any]
    # 工具注册时的 I/O schema（从 Tool/ToolManifest 获取）
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None
    depends_on: Optional[List[str]] = None  # 显式依赖的工具名列表
    risk_level: str = "low"


@dataclass
class DependencyGraph:
    """工具调用依赖 DAG"""
    nodes: Dict[str, ToolCallNode] = field(default_factory=dict)       # call_id → node
    edges: List[Tuple[str, str]] = field(default_factory=list)          # (from_call_id, to_call_id)
    tool_name_to_call_ids: Dict[str, List[str]] = field(default_factory=dict)  # tool_name → [call_id]

    def add_node(self, node: ToolCallNode) -> None:
        self.nodes[node.call_id] = node
        if node.tool_name not in self.tool_name_to_call_ids:
            self.tool_name_to_call_ids[node.tool_name] = []
        self.tool_name_to_call_ids[node.tool_name].append(node.call_id)

    def add_edge(self, from_id: str, to_id: str) -> None:
        if (from_id, to_id) not in self.edges:
            self.edges.append((from_id, to_id))

    def get_predecessors(self, node_id: str) -> List[str]:
        return [f for f, t in self.edges if t == node_id]

    def get_successors(self, node_id: str) -> List[str]:
        return [t for f, t in self.edges if f == node_id]


class ToolDependencyGraph:
    """从 tool_calls 列表构建 I/O 依赖 DAG。

    使用方式：
        graph = ToolDependencyGraph()
        dag = graph.build(tool_calls, tool_registry=_lookup_fn)
        if graph.has_cycle(dag):
            raise ValueError("循环依赖")
        layers = graph.topological_sort(dag)
    """

    # ── 构建依赖图 ─────────────────────────────────────────────────────────

    def build(
        self,
        tool_calls: list,
        *,
        tool_registry: Any = None,
    ) -> DependencyGraph:
        """分析 tool_calls 的 I/O 关系，构建依赖 DAG。

        Args:
            tool_calls: LLM 输出的工具调用列表，每项含 {"id", "name", "arguments"}
            tool_registry: 可选，用于查找工具注册信息（含 input_schema, output_schema, depends_on）

        Returns:
            DependencyGraph — 构建好的依赖图
        """
        dag = DependencyGraph()
        if not tool_calls:
            return dag

        # Phase 1: 为每个 tool_call 创建节点
        for tc in tool_calls:
            call_id = tc.get("id", "")
            tool_name = tc.get("name", "")
            params = tc.get("arguments", {})

            # 从工具注册表或 tool_call 自身获取 I/O schema
            input_schema = None
            output_schema = None
            depends_on = None
            risk_level = "low"

            if tool_registry is not None:
                tool_info = self._lookup_tool(tool_registry, tool_name)
                if tool_info:
                    input_schema = tool_info.get("input_schema")
                    output_schema = tool_info.get("output_schema")
                    depends_on = tool_info.get("depends_on")
                    risk_level = tool_info.get("risk_level", "low")

            # 当 tool_registry 不可用时，从 tool_call dict 自身读取（测试/内联场景）
            if input_schema is None:
                input_schema = tc.get("_input_schema")
            if output_schema is None:
                output_schema = tc.get("_output_schema")
            if depends_on is None:
                depends_on = tc.get("_depends_on")
            if risk_level == "low":
                risk_level = tc.get("_risk_level", "low")

            node = ToolCallNode(
                call_id=call_id,
                tool_name=tool_name,
                params=params,
                input_schema=input_schema,
                output_schema=output_schema,
                depends_on=depends_on,
                risk_level=risk_level,
            )
            dag.add_node(node)

        # Phase 2: 分析依赖关系
        call_ids = list(dag.nodes.keys())
        for i, call_a_id in enumerate(call_ids):
            node_a = dag.nodes[call_a_id]
            for call_b_id in call_ids[i + 1:]:
                node_b = dag.nodes[call_b_id]

                # (a) 显式 depends_on
                if self._has_explicit_dep(node_b, node_a):
                    dag.add_edge(call_a_id, call_b_id)
                    continue

                # (b) 参数值引用：call_b 的参数中引用了 call_a 的输出
                if self._has_param_reference(node_b, node_a):
                    dag.add_edge(call_a_id, call_b_id)
                    continue

                # (c) I/O schema 字段重叠：call_a 的 output 字段与 call_b 的 input 必填字段重叠
                if self._has_schema_overlap(node_a, node_b):
                    dag.add_edge(call_a_id, call_b_id)
                    continue

        return dag

    # ── 环检测 ─────────────────────────────────────────────────────────────

    def has_cycle(self, dag: DependencyGraph) -> bool:
        """DFS 三色标记法环检测。"""
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = {nid: WHITE for nid in dag.nodes}

        def dfs(node_id: str) -> bool:
            color[node_id] = GRAY
            for succ_id in dag.get_successors(node_id):
                if color[succ_id] == GRAY:
                    return True  # 发现环
                if color[succ_id] == WHITE:
                    if dfs(succ_id):
                        return True
            color[node_id] = BLACK
            return False

        for nid in dag.nodes:
            if color[nid] == WHITE:
                if dfs(nid):
                    return True
        return False

    # ── 拓扑排序 ───────────────────────────────────────────────────────────

    def topological_sort(self, dag: DependencyGraph) -> List[List[str]]:
        """Kahn 算法 → 分层执行计划。

        Returns:
            [[call_id_1, call_id_2], [call_id_3], ...]
            每层内无相互依赖，可并行执行。
        """
        if not dag.nodes:
            return []

        in_degree: Dict[str, int] = {nid: 0 for nid in dag.nodes}
        for from_id, to_id in dag.edges:
            if from_id in in_degree and to_id in in_degree:
                in_degree[to_id] += 1

        # 初始层：入度为 0 的节点
        queue: List[str] = [nid for nid, deg in in_degree.items() if deg == 0]
        layers: List[List[str]] = []

        while queue:
            current_layer = list(queue)
            layers.append(current_layer)
            next_queue: List[str] = []

            for nid in current_layer:
                for succ_id in dag.get_successors(nid):
                    if succ_id in in_degree:
                        in_degree[succ_id] -= 1
                        if in_degree[succ_id] == 0:
                            next_queue.append(succ_id)

            queue = next_queue

        # 检查是否有未处理的节点（环——理论上 build 时已检测）
        processed = sum(len(l) for l in layers)
        if processed < len(dag.nodes):
            remaining = [nid for nid in dag.nodes if nid not in set().union(*[set(l) for l in layers])]
            logger.warning(
                "tool_dependency.incomplete_sort processed=%d total=%d remaining=%s",
                processed, len(dag.nodes), remaining,
            )

        return layers

    # ── 参数验证 ───────────────────────────────────────────────────────────

    def validate_params(self, dag: DependencyGraph, layers: List[List[str]]) -> List[str]:
        """验证排序后每层的参数是否都能从前层获取。

        Returns:
            问题描述列表（空 = 全部通过）
        """
        issues: List[str] = []
        available_outputs: Set[str] = set()  # 所有前层工具的输出字段名

        for layer_idx, layer in enumerate(layers):
            for call_id in layer:
                node = dag.nodes.get(call_id)
                if not node:
                    continue

                # 检查必填参数是否可用
                if node.input_schema:
                    required = self._get_required_fields(node.input_schema)
                    for field in required:
                        if field not in available_outputs:
                            # 检查是否为本层另一工具的输出（同层不可依赖）
                            same_layer_outputs = set()
                            for other_id in layer:
                                other = dag.nodes.get(other_id)
                                if other and other.output_schema:
                                    same_layer_outputs.update(other.output_schema.keys())
                            if field in same_layer_outputs:
                                issues.append(
                                    f"工具 {node.tool_name}({call_id}) 的必填参数 '{field}' "
                                    f"依赖同层工具的输出，应重排到下一层"
                                )

            # 更新可用输出
            for call_id in layer:
                node = dag.nodes.get(call_id)
                if node and node.output_schema:
                    available_outputs.update(node.output_schema.keys())

        return issues

    # ── 内部辅助方法 ───────────────────────────────────────────────────────

    def _lookup_tool(self, tool_registry: Any, tool_name: str) -> Optional[Dict[str, Any]]:
        """从工具注册表查找工具信息。兼容 Tool 对象和 dict。"""
        try:
            # 兼容 MCPToolManager
            if hasattr(tool_registry, 'get_tool'):
                tool = tool_registry.get_tool(tool_name)
            elif hasattr(tool_registry, 'get'):
                tool = tool_registry.get(tool_name)
            else:
                return None

            if tool is None:
                return None

            if isinstance(tool, dict):
                return tool
            # Tool 对象 → 提取属性
            return {
                "input_schema": getattr(tool, 'input_schema', None),
                "output_schema": getattr(tool, 'output_schema', None),
                "depends_on": getattr(tool, 'depends_on', None),
                "risk_level": getattr(tool, 'risk_level', None) or (
                    tool.manifest.risk_level if getattr(tool, 'manifest', None) else "low"
                ),
            }
        except Exception:
            return None

    def _has_explicit_dep(self, node_b: ToolCallNode, node_a: ToolCallNode) -> bool:
        """node_b 显式声明依赖 node_a 的工具名。"""
        if not node_b.depends_on:
            return False
        return node_a.tool_name in node_b.depends_on

    def _has_param_reference(self, node_b: ToolCallNode, node_a: ToolCallNode) -> bool:
        """node_b 的参数值中引用 node_a 的输出（${tool_name.field} 或 ${prev.field}）。"""
        for param_value in node_b.params.values():
            if not isinstance(param_value, str):
                continue
            for match in _PARAM_REF_PATTERN.finditer(param_value):
                ref_tool = match.group(1)
                if ref_tool == "prev" or ref_tool == node_a.tool_name:
                    return True
        return False

    def _has_schema_overlap(self, node_a: ToolCallNode, node_b: ToolCallNode) -> bool:
        """node_a 的 output 字段与 node_b 的 input 必填字段重叠（非字面量参数）。"""
        if not node_a.output_schema or not node_b.input_schema:
            return False

        # 检查 node_b 的 params 中是否有值等于 node_a 输出字段名的情况（参数引用）
        # 以及 I/O schema 字段名直接匹配
        a_output_fields = set(node_a.output_schema.keys())
        b_input_required = self._get_required_fields(node_b.input_schema)

        # 如果 node_b 的必填参数已经在 params 中提供了字面量值，不算依赖
        for field in b_input_required:
            if field in a_output_fields:
                # 检查 node_b.params 中是否有该字段的字面量值
                if field not in node_b.params or node_b.params[field] is None:
                    return True  # 未提供字面量 → 依赖 node_a 的输出

        return False

    @staticmethod
    def _get_required_fields(schema: Dict[str, Any]) -> Set[str]:
        """从 JSON Schema 中提取必填字段。"""
        required = schema.get("required", [])
        if isinstance(required, list):
            return set(required)
        return set()
