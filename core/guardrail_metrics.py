"""护栏可观测性 — Prometheus 指标与统一事件记录（R-GD07）"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# ── Prometheus Counter 定义 ───────────────────────────────────────────────────

try:
    from prometheus_client import Counter

    docflow_guardrail_input_blocked_total = Counter(
        "docflow_guardrail_input_blocked_total",
        "Total input guardrail blocks",
        ["reason", "layer"],
    )

    docflow_guardrail_injection_detected_total = Counter(
        "docflow_guardrail_injection_detected_total",
        "Total injection pattern detections",
        ["confidence_bucket"],
    )

    docflow_guardrail_output_pii_detected_total = Counter(
        "docflow_guardrail_output_pii_detected_total",
        "Total PII detections in output",
        ["pii_type"],
    )

    docflow_guardrail_output_moderation_flagged_total = Counter(
        "docflow_guardrail_output_moderation_flagged_total",
        "Total output moderation flags",
        ["category"],
    )

    docflow_guardrail_consistency_mismatch_total = Counter(
        "docflow_guardrail_consistency_mismatch_total",
        "Total agent-tool consistency mismatches",
        ["tool_name"],
    )

    docflow_guardrail_param_constraint_violation_total = Counter(
        "docflow_guardrail_param_constraint_violation_total",
        "Total parameter constraint violations",
        ["tool_name", "constraint_type"],
    )

    _METRICS_AVAILABLE = True
except ImportError:
    _METRICS_AVAILABLE = False
    logger.info("prometheus_client 未安装，护栏指标禁用")


# ── 统一事件记录 ──────────────────────────────────────────────────────────────

def record_guardrail_event(
    event_type: str,
    details: Optional[Dict[str, Any]] = None,
) -> None:
    """记录护栏事件到 Prometheus 指标。

    Args:
        event_type: 事件类型，可选值：
            "input_blocked", "injection_detected", "pii_detected",
            "moderation_flagged", "consistency_mismatch", "param_constraint_violation"
        details: 事件详情，用于填充 label 值
    """
    if not _METRICS_AVAILABLE:
        return

    details = details or {}

    try:
        if event_type == "input_blocked":
            docflow_guardrail_input_blocked_total.labels(
                reason=details.get("reason", "unknown"),
                layer=details.get("layer", "rule"),
            ).inc()

        elif event_type == "injection_detected":
            similarity = float(details.get("similarity", 0))
            if similarity >= 0.95:
                bucket = "0.95-1.0"
            elif similarity >= 0.90:
                bucket = "0.90-0.95"
            else:
                bucket = "0.85-0.90"
            docflow_guardrail_injection_detected_total.labels(
                confidence_bucket=bucket,
            ).inc()

        elif event_type == "pii_detected":
            docflow_guardrail_output_pii_detected_total.labels(
                pii_type=details.get("pii_type", "unknown"),
            ).inc()

        elif event_type == "moderation_flagged":
            docflow_guardrail_output_moderation_flagged_total.labels(
                category=details.get("category", "unknown"),
            ).inc()

        elif event_type == "consistency_mismatch":
            docflow_guardrail_consistency_mismatch_total.labels(
                tool_name=details.get("tool_name", "unknown"),
            ).inc()

        elif event_type == "param_constraint_violation":
            docflow_guardrail_param_constraint_violation_total.labels(
                tool_name=details.get("tool_name", "unknown"),
                constraint_type=details.get("constraint_type", "unknown"),
            ).inc()

    except Exception as ex:
        logger.debug("guardrail_metrics record failed: %s", ex)


# ── 护栏摘要（供 /monitor 接口使用）───────────────────────────────────────────

def guardrail_summary() -> Dict[str, Any]:
    """返回护栏指标摘要（最近 1h 各层拦截统计）。

    当 prometheus_client 不可用时返回空字典。
    """
    if not _METRICS_AVAILABLE:
        return {}

    def _counter_1h(counter: Counter) -> float:
        """估算最近 1h 的增量（简化实现：返回累计值）。"""
        try:
            total = 0.0
            for sample in counter.collect():
                for s in sample.samples:
                    if s.name.endswith("_total"):
                        total += s.value
            return total
        except Exception:
            return 0.0

    return {
        "input_blocked_total": _counter_1h(docflow_guardrail_input_blocked_total),
        "injection_detected_total": _counter_1h(docflow_guardrail_injection_detected_total),
        "output_pii_detected_total": _counter_1h(docflow_guardrail_output_pii_detected_total),
        "output_moderation_flagged_total": _counter_1h(docflow_guardrail_output_moderation_flagged_total),
        "consistency_mismatches_total": _counter_1h(docflow_guardrail_consistency_mismatch_total),
        "param_constraint_violations_total": _counter_1h(docflow_guardrail_param_constraint_violation_total),
        "metrics_available": True,
    }
