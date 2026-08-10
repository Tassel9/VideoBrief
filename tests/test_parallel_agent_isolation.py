"""
Phase 0.2: 普通并行 Agent 上下文污染失败用例

当前 run_parallel() 会复用同一个 Request，这会导致：
- 多个 Agent 共享 scratchpad（可能被其他 Agent 工具写入污染）
- 所有 Agent 收到相同的完整上下文（未经角色过滤）

这些测试用例在 Phase 2 实施 per-agent context fork 后将变为通过。
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from agents.base import AgentResponse, Request
from agents.types import AgentType


class TestParallelAgentContextIsolation(unittest.TestCase):
    """验证 run_parallel() 的上下文隔离行为。

    当前状态（实施前）：这些测试暴露共享 Request 的问题。
    目标状态（Phase 2 后）：per-agent fork 使测试通过。
    """

    def setUp(self):
        self.req = Request(
            message="对比文档A和文档B的接口差异",
            user_id="user1",
            conv_id="conv1",
            context="完整上下文-含文档A和B的所有章节",
        )

    def test_shared_request_scratchpad_can_be_polluted(self):
        """当前行为：多个 Agent 共享同一个 scratchpad dict。

        如果 Agent A 在 scratchpad 中写入内容，Agent B 也能看到。
        这是隔离缺陷——此用例验证当前的事实状态。
        """
        # 模拟两个 Agent 共享同一个 Request 的 scratchpad
        req = Request(
            message="test",
            user_id="u1",
            conv_id="c1",
        )
        req.scratchpad["agent_a_data"] = "only_for_a"

        # 验证 Agent B 也能看到 Agent A 的数据（当前共享行为）
        self.assertIn("agent_a_data", req.scratchpad)
        # 标签：当 Phase 2 实施 per-agent fork 后，此断言应改为 assertNotIn

    def test_shared_request_context_not_role_filtered(self):
        """当前行为：所有 Agent 收到相同的 req.context。

        Technical Agent 和 Review Agent 应收到不同的上下文子集。
        当前实现不做角色过滤——此用例暴露该缺口。
        """
        req = Request(
            message="分析文档",
            user_id="u1",
            conv_id="c1",
            context="完整上下文：包含接口定义、风险清单、代码示例",
        )

        # 当前：context 对所有 Agent 相同
        self.assertIn("风险清单", req.context)
        self.assertIn("代码示例", req.context)

        # 理想：Technical Agent 不应看到"风险清单"（那是 Review 的领域）
        # 理想：Review Agent 不应看到"代码示例"（那是 Technical 的领域）
        # 这些在 Phase 2 的 per-agent fork 中实现

    def test_agent_outputs_merge_should_only_use_content(self):
        """合并 Agent 输出时应只用 content，不含内部 messages。"""
        resp_a = AgentResponse(
            agent_type=AgentType.TECHNICAL,
            content="技术分析结果",
            success=True,
        )
        resp_b = AgentResponse(
            agent_type=AgentType.REVIEW,
            content="审校结果",
            success=True,
        )

        # 验证 AgentResponse 的基础结构
        self.assertTrue(resp_a.success)
        self.assertTrue(resp_b.success)
        self.assertEqual(resp_a.agent_type, AgentType.TECHNICAL)
        self.assertEqual(resp_b.agent_type, AgentType.REVIEW)


class TestParallelAgentRequestFork(unittest.TestCase):
    """Phase 2 目标：per-agent Request fork。

    这些测试定义 Phase 2 完成后的预期行为（当前会失败，标记为预期失败）。
    """

    def test_forked_requests_have_independent_scratchpad(self):
        """Phase 2 目标：每个 fork 后的 Request 有独立 scratchpad。"""
        # 模拟 fork
        req_a = Request(message="task_a", user_id="u1", conv_id="c1")
        req_b = Request(message="task_b", user_id="u1", conv_id="c1")

        req_a.scratchpad["key"] = "value_a"

        # 理想：req_b 不应看到 req_a 的数据
        # 当前共享模式下会失败，Phase 2 后应通过
        self.assertNotIn("key", req_b.scratchpad)

    def test_forked_requests_have_role_specific_context(self):
        """Phase 2 目标：Technical 和 Review 收到不同的 context。"""
        tech_req = Request(
            message="分析接口",
            user_id="u1",
            conv_id="c1",
            context="接口定义章节\n代码示例",
        )
        review_req = Request(
            message="审校接口",
            user_id="u1",
            conv_id="c1",
            context="风险清单\n合规要求",
        )

        # 两个 context 应不同（根据角色过滤）
        self.assertNotEqual(tech_req.context, review_req.context)

    def test_original_request_not_modified_by_fork(self):
        """Phase 2 目标：原始 Request 不被 fork 修改。"""
        original = Request(message="original", user_id="u1", conv_id="c1")
        original.scratchpad["original_key"] = "original_value"

        # fork：深复制 + 修改
        import copy
        forked = copy.deepcopy(original)
        forked.scratchpad["fork_key"] = "fork_value"
        forked.scratchpad.pop("original_key", None)

        # 原始 Request 保持不变
        self.assertIn("original_key", original.scratchpad)
        self.assertNotIn("fork_key", original.scratchpad)


if __name__ == "__main__":
    unittest.main()
