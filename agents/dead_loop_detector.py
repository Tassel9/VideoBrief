"""
ReAct 循环死循环检测器。

基于 ToolTrace 序列检测重复模式：
  - DL-SAME-TOOL: 连续 N 步调用同一工具
  - DL-SAME-PARAMS: 连续 N 步同工具 + 参数高度相似
  - DL-NO-NEW-INFO: 连续 N 步无实质性新信息
  - DL-ALL-FAIL: 连续 N 步工具全部失败

动作链：首次触发 → 注入提示消息 + 允许继续 1 轮 → 再次触发 → 强制终止。
所有阈值通过环境变量可配置。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _param_fingerprint(params: Dict[str, Any]) -> str:
    """对工具参数做轻量指纹（用于去重 key）。"""
    try:
        canonical = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        canonical = str(params or {})
    return hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()[:16]


def _param_similarity(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    """计算两组参数的文本相似度（0~1）。"""
    try:
        sa = json.dumps(a or {}, sort_keys=True, ensure_ascii=False, default=str)
        sb = json.dumps(b or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        sa = str(a or {})
        sb = str(b or {})
    return SequenceMatcher(None, sa, sb).ratio()


def _observation_entropy(observations: List[str]) -> float:
    """计算最近 N 步 observation 的文本差异度（0~1，越低越相似）。"""
    if len(observations) < 2:
        return 1.0
    similarities = []
    for i in range(len(observations) - 1):
        try:
            s = SequenceMatcher(None, observations[i] or "", observations[i + 1] or "").ratio()
        except Exception:
            s = 0.0
        similarities.append(s)
    if not similarities:
        return 1.0
    return 1.0 - (sum(similarities) / len(similarities))


@dataclass
class DeadLoopDetection:
    """死循环检测结果。"""
    triggered: bool
    rule_id: str = ""
    detail: str = ""
    recent_traces_summary: List[str] = field(default_factory=list)


class DeadLoopDetector:
    """ReAct 循环死循环检测器。

    使用方式:
        detector = DeadLoopDetector()
        for step in range(max_steps):
            ...
            detection = detector.check(traces)
            if detection.triggered:
                if detector.should_force_terminate():
                    break
                else:
                    detector.record_warning()
                    messages.append({"role": "user", "content": detection.detail})
    """

    def __init__(
        self,
        same_tool_threshold: Optional[int] = None,
        same_params_threshold: Optional[int] = None,
        no_new_info_threshold: Optional[int] = None,
        all_fail_threshold: Optional[int] = None,
        param_similarity_min: float = 0.8,
        max_warnings_before_force: int = 1,
    ):
        self.same_tool_threshold = same_tool_threshold or int(
            os.getenv("DEAD_LOOP_SAME_TOOL_THRESHOLD", "3"))
        self.same_params_threshold = same_params_threshold or int(
            os.getenv("DEAD_LOOP_SAME_PARAMS_THRESHOLD", "2"))
        self.no_new_info_threshold = no_new_info_threshold or int(
            os.getenv("DEAD_LOOP_NO_NEW_INFO_THRESHOLD", "3"))
        self.all_fail_threshold = all_fail_threshold or int(
            os.getenv("DEAD_LOOP_ALL_FAIL_THRESHOLD", "3"))
        self.param_similarity_min = param_similarity_min
        self.max_warnings_before_force = max_warnings_before_force
        self._warning_count = 0

    # ── 公开接口 ──────────────────────────────────────────────────────────

    def check(self, traces: List[Any]) -> DeadLoopDetection:
        """检查最近 N 步是否存在死循环模式。

        按优先级依次检查: SAME-PARAMS > SAME-TOOL > NO-NEW-INFO > ALL-FAIL。
        """
        if len(traces) < 2:
            return DeadLoopDetection(triggered=False)

        for method in [
            self._check_same_params,
            self._check_same_tool,
            self._check_no_new_info,
            self._check_all_fail,
        ]:
            result = method(traces)
            if result.triggered:
                return result
        return DeadLoopDetection(triggered=False)

    def should_force_terminate(self) -> bool:
        """警告次数已耗尽，应强制终止。"""
        return self._warning_count >= self.max_warnings_before_force

    def record_warning(self) -> None:
        """记录一次警告。"""
        self._warning_count += 1

    @property
    def warning_count(self) -> int:
        return self._warning_count

    # ── 规则实现 ──────────────────────────────────────────────────────────

    def _check_same_tool(self, traces: List[Any]) -> DeadLoopDetection:
        """DL-SAME-TOOL: 连续 N 步调用同一工具。"""
        threshold = min(self.same_tool_threshold, len(traces))
        if threshold < 2:
            return DeadLoopDetection(triggered=False)
        recent = traces[-threshold:]
        tool_names = [getattr(t, "tool_name", "") for t in recent if getattr(t, "tool_name", "")]
        if len(tool_names) < threshold:
            return DeadLoopDetection(triggered=False)
        if len(set(tool_names)) == 1:
            tool = tool_names[0]
            logger.warning("dead_loop.same_tool tool=%s count=%d", tool, threshold)
            return DeadLoopDetection(
                triggered=True,
                rule_id="DL-SAME-TOOL",
                detail=(
                    f"你已经连续 {threshold} 次调用 {tool}。"
                    f"如果之前的调用没有获得满意结果，请换一种工具或思路，"
                    f"或者基于已有信息直接给出回答。"
                ),
                recent_traces_summary=[
                    f"step {getattr(t, 'step_index', '?')}: "
                    f"{getattr(t, 'tool_name', '?')}"
                    f"({_param_fingerprint(getattr(t, 'params', {}))}) → "
                    f"{'success' if getattr(t, 'success', False) else 'fail'}"
                    for t in recent
                ],
            )
        return DeadLoopDetection(triggered=False)

    def _check_same_params(self, traces: List[Any]) -> DeadLoopDetection:
        """DL-SAME-PARAMS: 同工具 + 高相似度参数。"""
        threshold = min(self.same_params_threshold, len(traces))
        if threshold < 2:
            return DeadLoopDetection(triggered=False)
        recent = traces[-threshold:]
        tool_names = [getattr(t, "tool_name", "") for t in recent if getattr(t, "tool_name", "")]
        if len(tool_names) < threshold or len(set(tool_names)) != 1:
            return DeadLoopDetection(triggered=False)
        params_list = [getattr(t, "params", {}) or {} for t in recent]
        for i in range(len(params_list) - 1):
            if _param_similarity(params_list[i], params_list[i + 1]) < self.param_similarity_min:
                return DeadLoopDetection(triggered=False)
        tool = tool_names[0]
        logger.warning("dead_loop.same_params tool=%s count=%d", tool, threshold)
        return DeadLoopDetection(
            triggered=True,
            rule_id="DL-SAME-PARAMS",
            detail=(
                f"你已经连续 {threshold} 次用几乎相同的参数调用 {tool}，"
                f"但未获得新信息。请停止重复调用，换一种思路或基于已有信息直接回答。"
            ),
            recent_traces_summary=[
                f"step {getattr(t, 'step_index', '?')}: "
                f"{getattr(t, 'tool_name', '?')}"
                f"({_param_fingerprint(getattr(t, 'params', {}))})"
                for t in recent
            ],
        )

    def _check_no_new_info(self, traces: List[Any]) -> DeadLoopDetection:
        """DL-NO-NEW-INFO: 成功但没有实质性新内容。"""
        threshold = min(self.no_new_info_threshold, len(traces))
        if threshold < 2:
            return DeadLoopDetection(triggered=False)
        recent_success = [
            t for t in traces[-threshold:]
            if getattr(t, "success", False) and getattr(t, "observation", "")
        ]
        if len(recent_success) < threshold:
            return DeadLoopDetection(triggered=False)
        observations = [getattr(t, "observation", "") or "" for t in recent_success]
        entropy = _observation_entropy(observations)
        if entropy < 0.15:
            logger.warning("dead_loop.no_new_info count=%d entropy=%.3f", threshold, entropy)
            return DeadLoopDetection(
                triggered=True,
                rule_id="DL-NO-NEW-INFO",
                detail=(
                    f"最近 {threshold} 次工具调用返回的结果高度相似，"
                    f"没有获得新的有效信息。请基于已有信息直接给出回答。"
                ),
                recent_traces_summary=[
                    f"step {getattr(t, 'step_index', '?')}: "
                    f"{getattr(t, 'tool_name', '?')} → "
                    f"{str(getattr(t, 'observation', ''))[:120]}..."
                    for t in recent_success
                ],
            )
        return DeadLoopDetection(triggered=False)

    def _check_all_fail(self, traces: List[Any]) -> DeadLoopDetection:
        """DL-ALL-FAIL: 连续全部失败。"""
        threshold = min(self.all_fail_threshold, len(traces))
        if threshold < 2:
            return DeadLoopDetection(triggered=False)
        recent = traces[-threshold:]
        if len(recent) < threshold:
            return DeadLoopDetection(triggered=False)
        if all(not getattr(t, "success", False) for t in recent):
            failed_tools = [getattr(t, "tool_name", "") for t in recent if getattr(t, "tool_name", "")]
            errors = [getattr(t, "error", "") for t in recent if getattr(t, "error", "")]
            logger.warning(
                "dead_loop.all_fail count=%d tools=%s errors=%s",
                threshold, failed_tools, errors,
            )
            return DeadLoopDetection(
                triggered=True,
                rule_id="DL-ALL-FAIL",
                detail=(
                    f"最近 {threshold} 次工具调用全部失败。"
                    f"失败的工具: {', '.join(failed_tools) if failed_tools else 'unknown'}。"
                    f"请告知用户当前无法完成此任务，并说明原因。"
                ),
                recent_traces_summary=[
                    f"step {getattr(t, 'step_index', '?')}: "
                    f"{getattr(t, 'tool_name', '?')} → FAIL: {getattr(t, 'error', '?')}"
                    for t in recent
                ],
            )
        return DeadLoopDetection(triggered=False)
