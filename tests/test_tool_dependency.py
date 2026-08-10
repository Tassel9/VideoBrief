# tests/test_tool_dependency.py — 工具依赖图 + 拓扑排序 单元测试
"""
R-TCO01: ToolDependencyGraph 单元测试
覆盖：无依赖、线性依赖、分叉依赖、合并依赖、循环依赖检测、显式 depends_on、参数字面量
"""
import pytest
from agents.tool_dependency import (
    DependencyGraph,
    ToolCallNode,
    ToolDependencyGraph,
)


def _make_tc(call_id: str, tool_name: str, params=None,
             input_schema=None, output_schema=None, depends_on=None, risk_level="low"):
    return {
        "id": call_id,
        "name": tool_name,
        "arguments": params or {},
        "_input_schema": input_schema,
        "_output_schema": output_schema,
        "_depends_on": depends_on,
        "_risk_level": risk_level,
    }


class MockToolRegistry:
    """模拟工具注册表"""
    def __init__(self, tools: dict = None):
        self._tools = tools or {}

    def get_tool(self, name: str):
        return self._tools.get(name)

    def get(self, name: str):
        return self._tools.get(name)


class TestToolDependencyGraph:

    def setup_method(self):
        self.graph = ToolDependencyGraph()

    # ── 无依赖场景 ──────────────────────────────────────────────────────

    def test_no_dependency_single_tool(self):
        """单工具：无依赖边"""
        tcs = [_make_tc("1", "doc_search")]
        dag = self.graph.build(tcs)
        assert len(dag.nodes) == 1
        assert len(dag.edges) == 0
        assert not self.graph.has_cycle(dag)

    def test_no_dependency_independent_tools(self):
        """两个独立工具：无依赖边"""
        tcs = [
            _make_tc("1", "doc_search"),
            _make_tc("2", "knowledge_search"),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.nodes) == 2
        assert len(dag.edges) == 0
        assert not self.graph.has_cycle(dag)

    # ── 显式 depends_on ─────────────────────────────────────────────────

    def test_explicit_depends_on(self):
        """显式声明 depends_on → 建立依赖边"""
        tcs = [
            _make_tc("1", "doc_search"),
            _make_tc("2", "doc_read", depends_on=["doc_search"]),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 1
        assert ("1", "2") in dag.edges

    # ── 参数值引用 ─────────────────────────────────────────────────────

    def test_param_reference_pattern(self):
        """call_b 参数引用 ${prev.doc_id} → 建立依赖边"""
        tcs = [
            _make_tc("1", "doc_search", params={"query": "test"}),
            _make_tc("2", "doc_read", params={"doc_id": "${prev.doc_id}"}),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 1
        assert ("1", "2") in dag.edges

    def test_param_reference_by_tool_name(self):
        """call_b 参数引用 ${doc_search.doc_id} → 建立依赖边"""
        tcs = [
            _make_tc("1", "doc_search", params={"query": "test"}),
            _make_tc("2", "doc_read", params={"doc_id": "${doc_search.doc_id}"}),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 1
        assert ("1", "2") in dag.edges

    # ── I/O schema 重叠 ────────────────────────────────────────────────

    def test_schema_overlap_missing_param(self):
        """call_a 输出字段 = call_b 必填字段，且 call_b 未提供该参数 → 依赖"""
        tcs = [
            _make_tc("1", "doc_search",
                     output_schema={"doc_id": {"type": "string"}}),
            _make_tc("2", "doc_read",
                     params={"page": 1},
                     input_schema={
                         "type": "object",
                         "properties": {"doc_id": {"type": "string"}},
                         "required": ["doc_id"],
                     }),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 1
        assert ("1", "2") in dag.edges

    def test_schema_overlap_provided_param_no_dep(self):
        """call_a 输出字段 = call_b 必填字段，但 call_b 已提供字面量 → 不建立依赖"""
        tcs = [
            _make_tc("1", "doc_search",
                     output_schema={"doc_id": {"type": "string"}}),
            _make_tc("2", "doc_read",
                     params={"doc_id": "doc-123", "page": 1},
                     input_schema={
                         "type": "object",
                         "properties": {"doc_id": {"type": "string"}},
                         "required": ["doc_id"],
                     }),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 0  # 已提供字面量

    # ── 循环依赖检测 ───────────────────────────────────────────────────

    def test_cycle_detection_simple(self):
        """A→B→A 环检测"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        dag.add_node(ToolCallNode(call_id="2", tool_name="B", params={}))
        dag.add_edge("1", "2")
        dag.add_edge("2", "1")
        assert self.graph.has_cycle(dag)

    def test_no_cycle_linear(self):
        """线性链 A→B→C 无环"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        dag.add_node(ToolCallNode(call_id="2", tool_name="B", params={}))
        dag.add_node(ToolCallNode(call_id="3", tool_name="C", params={}))
        dag.add_edge("1", "2")
        dag.add_edge("2", "3")
        assert not self.graph.has_cycle(dag)

    # ── 拓扑排序 ───────────────────────────────────────────────────────

    def test_topological_sort_single(self):
        """单节点"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        layers = self.graph.topological_sort(dag)
        assert layers == [["1"]]

    def test_topological_sort_linear_chain(self):
        """线性链 A→B→C"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        dag.add_node(ToolCallNode(call_id="2", tool_name="B", params={}))
        dag.add_node(ToolCallNode(call_id="3", tool_name="C", params={}))
        dag.add_edge("1", "2")
        dag.add_edge("2", "3")
        layers = self.graph.topological_sort(dag)
        assert layers == [["1"], ["2"], ["3"]]

    def test_topological_sort_diamond(self):
        """菱形依赖 A→B,C → D"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        dag.add_node(ToolCallNode(call_id="2", tool_name="B", params={}))
        dag.add_node(ToolCallNode(call_id="3", tool_name="C", params={}))
        dag.add_node(ToolCallNode(call_id="4", tool_name="D", params={}))
        dag.add_edge("1", "2")
        dag.add_edge("1", "3")
        dag.add_edge("2", "4")
        dag.add_edge("3", "4")
        layers = self.graph.topological_sort(dag)
        assert layers[0] == ["1"]
        assert set(layers[1]) == {"2", "3"}  # B、C 可并行
        assert layers[2] == ["4"]

    def test_topological_sort_independent(self):
        """无依赖：全部在同一层"""
        dag = DependencyGraph()
        dag.add_node(ToolCallNode(call_id="1", tool_name="A", params={}))
        dag.add_node(ToolCallNode(call_id="2", tool_name="B", params={}))
        dag.add_node(ToolCallNode(call_id="3", tool_name="C", params={}))
        layers = self.graph.topological_sort(dag)
        assert len(layers) == 1
        assert set(layers[0]) == {"1", "2", "3"}

    def test_topological_sort_empty(self):
        """空图"""
        dag = DependencyGraph()
        layers = self.graph.topological_sort(dag)
        assert layers == []

    # ── 参数字面量不建立伪依赖 ─────────────────────────────────────────

    def test_literal_param_no_fake_dep(self):
        """参数为字面量（非引用模式）→ 不建立依赖"""
        tcs = [
            _make_tc("1", "doc_search", params={"query": "hello"}),
            _make_tc("2", "read_document", params={"doc_id": "doc-001"}),
        ]
        dag = self.graph.build(tcs)
        assert len(dag.edges) == 0

    # ── 工具注册表集成 ────────────────────────────────────────────────

    def test_with_tool_registry(self):
        """通过 tool_registry 获取 I/O schema + depends_on"""
        registry = MockToolRegistry({
            "doc_search": type("MockTool", (), {
                "output_schema": {"doc_id": {"type": "string"}},
                "depends_on": None,
                "input_schema": None,
                "risk_level": "low",
                "manifest": None,
            })(),
            "doc_read": type("MockTool", (), {
                "input_schema": {
                    "type": "object",
                    "properties": {"doc_id": {"type": "string"}},
                    "required": ["doc_id"],
                },
                "output_schema": None,
                "depends_on": None,
                "risk_level": "low",
                "manifest": None,
            })(),
        })
        tcs = [
            {"id": "1", "name": "doc_search", "arguments": {"query": "test"}},
            {"id": "2", "name": "doc_read", "arguments": {"page": 1}},
        ]
        dag = self.graph.build(tcs, tool_registry=registry)
        assert len(dag.edges) == 1
        assert ("1", "2") in dag.edges
